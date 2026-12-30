"""Ingestion pipeline (sync only: no asyncio, no asyncpg)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import delete, func, insert, text, update

from app.cache.invalidation import invalidate_tenant_cache
from app.config import get_settings
from app.db.models import Chunk, Document
from app.ingestion.chunker import ChunkDraft, chunk_blocks
from app.ingestion.errors import NoExtractableText, PermanentIngestionError, UnsupportedFileType
from app.ingestion.parsers.base import Parser
from app.ingestion.parsers.markdown_parser import MarkdownParser
from app.ingestion.parsers.pdf_parser import PdfParser
from app.observability.timings import IngestionTimings
from app.worker.job_state import heartbeat, transition

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from app.providers.embeddings.base import Embedder
    from app.storage.s3 import S3Storage

logger = structlog.get_logger(__name__)

_PARSERS: dict[str, Callable[[], Parser]] = {
    "application/pdf": PdfParser,
    "text/markdown": MarkdownParser,
}


def _beat(session_factory: sessionmaker[Session], job_id: uuid.UUID) -> None:
    with session_factory() as session:
        heartbeat(session, job_id)
        session.commit()


def _embed(embedder: Embedder, drafts: list[ChunkDraft], batch_size: int) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(drafts), batch_size):
        batch = drafts[start : start + batch_size]
        batch_vectors = embedder.embed_documents([d.embedding_input for d in batch])
        if len(batch_vectors) != len(batch):
            raise RuntimeError(f"embedder returned {len(batch_vectors)} vectors for {len(batch)}")
        vectors.extend(batch_vectors)
    return vectors


def process_job(
    session_factory: sessionmaker[Session],
    storage: S3Storage,
    embedder: Embedder,
    job_id: uuid.UUID,
    timings: IngestionTimings | None = None,
) -> bool:
    """Parse, chunk, embed and atomically replace a document's chunks.

    The job must already be `PROCESSING` (claimed by the task). Returns False when the final
    `PROCESSING -> COMPLETED` compare-and-set was lost (nothing is written in that case).
    ``timings`` (optional) is filled with stage durations for the ``ingestion_job_summary`` log.
    """
    settings = get_settings()
    timings = timings if timings is not None else IngestionTimings()

    # (1) fetch job + document, then release the connection
    with session_factory() as session:
        row = (
            session.execute(
                text(
                    "SELECT j.tenant_id, j.document_id, d.title, d.s3_key, d.content_type, "
                    "d.allowed_roles FROM ingestion_jobs j "
                    "JOIN documents d ON d.id = j.document_id WHERE j.id = :job_id"
                ),
                {"job_id": job_id},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise PermanentIngestionError(f"job {job_id} or its document no longer exists")
    tenant_id: str = row["tenant_id"]
    document_id: uuid.UUID = row["document_id"]
    allowed_roles: list[str] = list(row["allowed_roles"])
    _beat(session_factory, job_id)

    # (2) download
    data = storage.get_bytes(row["s3_key"])
    _beat(session_factory, job_id)

    # (3) parse
    parser_factory = _PARSERS.get(row["content_type"])
    if parser_factory is None:
        raise UnsupportedFileType(f"unsupported content type {row['content_type']!r}")
    t = time.perf_counter()
    parsed = parser_factory().parse(data)
    timings.parse_ms += (time.perf_counter() - t) * 1000.0
    _beat(session_factory, job_id)

    # (4) chunk
    t = time.perf_counter()
    drafts = chunk_blocks(parsed.blocks, row["title"])
    timings.parse_ms += (time.perf_counter() - t) * 1000.0
    if not drafts:
        raise NoExtractableText("document produced no chunks")
    _beat(session_factory, job_id)

    # (5) embed outside any DB transaction
    t = time.perf_counter()
    vectors = _embed(embedder, drafts, settings.EMBED_BATCH_SIZE)
    timings.embed_ms += (time.perf_counter() - t) * 1000.0
    _beat(session_factory, job_id)

    # (6) one short transaction: CAS, replace chunks, update document
    rows = [
        {
            "tenant_id": tenant_id,
            "document_id": document_id,
            "allowed_roles": allowed_roles,
            "chunk_index": d.chunk_index,
            "page_start": d.page_start,
            "page_end": d.page_end,
            "section_path": d.section_path,
            "content": d.content,
            "token_estimate": d.token_estimate,
            "embedding": vec,
            "embedding_model": embedder.model_name,
        }
        for d, vec in zip(drafts, vectors, strict=True)
    ]
    t = time.perf_counter()
    with session_factory() as session:
        if not transition(session, job_id, ["PROCESSING"], "COMPLETED", completed_at=func.now()):
            session.rollback()
            logger.warning("job_completion_cas_lost", job_id=str(job_id))
            return False
        session.execute(delete(Chunk).where(Chunk.document_id == document_id))
        session.execute(insert(Chunk), rows)
        session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(
                page_count=parsed.page_count,
                embedding_model=embedder.model_name,
                ingested_at=func.now(),
            )
        )
        session.commit()
    timings.db_ms += (time.perf_counter() - t) * 1000.0
    timings.chunks = len(rows)
    logger.info("job_completed", job_id=str(job_id), chunks=len(rows))

    # (7) post-commit cache invalidation; a failure leaves cache_invalidated_at NULL
    try:
        invalidate_tenant_cache(tenant_id)
        with session_factory() as session:
            session.execute(
                text("UPDATE ingestion_jobs SET cache_invalidated_at = now() WHERE id = :id"),
                {"id": job_id},
            )
            session.commit()
    except Exception:
        logger.exception("cache_invalidation_failed", job_id=str(job_id))
    return True
