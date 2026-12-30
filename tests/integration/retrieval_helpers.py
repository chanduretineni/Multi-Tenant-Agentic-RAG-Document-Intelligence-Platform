"""Shared fixtures/helpers for retrieval integration tests (rows are inserted directly)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import get_settings
from app.core.hashing import normalize_query
from app.providers.embeddings.mock import MockEmbedder
from app.providers.rerank.base import Reranker
from app.providers.rerank.mock import MockReranker
from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker
from app.retrieval.sql import vector_literal


def dim() -> int:
    return get_settings().EMBEDDING_DIM


def mock_embedder() -> MockEmbedder:
    return MockEmbedder(dim=dim())


def text_vec(content: str) -> list[float]:
    """The vector the service computes for a query equal to ``content`` (mock embedder)."""
    return mock_embedder().embed_query(normalize_query(content))


def ensure_tenant(engine: Engine, tenant_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:t, :t) ON CONFLICT (id) DO NOTHING"),
            {"t": tenant_id},
        )


def insert_doc(
    engine: Engine,
    *,
    tenant: str,
    slug: str,
    roles: Sequence[str],
    chunks: Sequence[tuple[str, list[float]]],
    page: int = 1,
    section_path: str = "",
) -> uuid.UUID:
    """Insert one document and its chunks (content, embedding); returns the document id."""
    ensure_tenant(engine, tenant)
    doc_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO documents (id, tenant_id, slug, title, filename, content_type, "
                "size_bytes, sha256, s3_key, allowed_roles, uploaded_by) VALUES "
                "(:id, :t, :slug, :title, 'f.md', 'text/markdown', 1, :sha, :key, :roles, 'seed')"
            ),
            {
                "id": doc_id,
                "t": tenant,
                "slug": slug,
                "title": slug.replace("-", " ").title(),
                "sha": uuid.uuid4().hex + uuid.uuid4().hex,
                "key": f"{tenant}/{slug}",
                "roles": list(roles),
            },
        )
        for index, (content, vec) in enumerate(chunks):
            conn.execute(
                text(
                    "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, "
                    "page_start, page_end, section_path, content, token_estimate, embedding, "
                    "embedding_model) VALUES (:t, :d, :roles, :i, :p, :p, :sp, :c, 5, "
                    "CAST(:v AS vector), 'mock')"
                ),
                {
                    "t": tenant,
                    "d": doc_id,
                    "roles": list(roles),
                    "i": index,
                    "p": page,
                    "sp": section_path,
                    "c": content,
                    "v": vector_literal(vec),
                },
            )
    return doc_id


def allowed_chunk_ids(engine: Engine, tenant: str, roles: Sequence[str]) -> set[str]:
    """Ground truth computed independently of the retrieval SQL."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id FROM chunks WHERE tenant_id = :t AND allowed_roles && CAST(:r AS text[])"
            ),
            {"t": tenant, "r": list(roles)},
        ).scalars()
        return {str(r) for r in rows}


def make_service(async_engine: AsyncEngine, reranker: Reranker | None = None) -> RetrievalService:
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    return RetrievalService(
        embedder=mock_embedder(),
        reranker=reranker or MockReranker(),
        repo_factory=repo_factory_from_sessionmaker(sm),
        cache=None,
        settings=get_settings(),
    )
