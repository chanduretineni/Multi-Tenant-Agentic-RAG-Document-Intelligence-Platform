"""Shared temporary corpus DB and retrieval harness for calibration and Tier-1 evals."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.db.models import Document, IngestionJob, Tenant
from app.db.session_sync import build_sync_engine
from app.ingestion.pipeline import process_job
from app.providers.embeddings.local_st import LocalSentenceTransformerEmbedder
from app.providers.rerank.cross_encoder import CrossEncoderReranker
from app.retrieval.schemas import RetrievalMode, RetrievalResult
from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker
from evals.schema import GoldenEntry
from evals.validate_golden import DEFAULT_DATASET, REPO_ROOT, load_jsonl, load_manifest

if TYPE_CHECKING:
    from app.storage.s3 import S3Storage

TENANT_NAMES = {
    "acme_corp": "Acme Corp",
    "globex_inc": "Globex Inc",
}

INTENT_TO_TOOL = {
    "document_qa": "hybrid_rag_retrieval",
    "metadata_lookup": "tenant_stats_lookup",
    "actionable_workflow": "create_compliance_ticket",
    "out_of_scope": "none",
}


class _LocalDemoStorage:
    """Read committed demo PDFs directly from ``data/demo/`` without touching MinIO."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def get_bytes(self, key: str) -> bytes:
        return (self._root / key).read_bytes()


def _alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.attributes["sqlalchemy_url"] = url
    return cfg


def load_golden_entries(path: Path = DEFAULT_DATASET) -> list[GoldenEntry]:
    return [GoldenEntry.model_validate(raw) for raw in load_jsonl(path)]


@dataclass
class DemoCorpusHarness(AbstractContextManager["DemoCorpusHarness"]):
    db_name: str
    sync_url: str
    async_url: str
    sync_engine: Engine
    embedder: LocalSentenceTransformerEmbedder
    reranker: CrossEncoderReranker
    settings: Settings
    manifest: dict[str, Any]
    _async_engines: dict[int, tuple[AsyncEngine, async_sessionmaker[AsyncSession]]] = field(
        default_factory=dict, init=False, repr=False
    )

    def _sessionmaker_for_loop(self) -> async_sessionmaker[AsyncSession]:
        loop_id = id(asyncio.get_running_loop())
        pair = self._async_engines.get(loop_id)
        if pair is None:
            engine = create_async_engine(self.async_url, pool_pre_ping=True)
            sm = async_sessionmaker(engine, expire_on_commit=False)
            pair = (engine, sm)
            self._async_engines[loop_id] = pair
        return pair[1]

    async def aclose_loop_engines(self) -> None:
        for engine, _ in list(self._async_engines.values()):
            await engine.dispose()
        self._async_engines.clear()

    async def retrieve(self, row: GoldenEntry, mode: RetrievalMode) -> RetrievalResult:
        """Run ``RetrievalService.search`` under *row*'s tenant and roles."""
        sm = self._sessionmaker_for_loop()
        token = set_auth_context(
            AuthContext(sub="eval", tenant_id=row.tenant_id, roles=frozenset(row.roles))
        )
        try:
            service = RetrievalService(
                embedder=self.embedder,
                reranker=self.reranker,
                repo_factory=repo_factory_from_sessionmaker(sm),
                cache=None,
                settings=self.settings,
            )
            return await service.search(
                row.query,
                mode=mode,
                top_k=self.settings.FINAL_TOP_K,
                use_cache=False,
            )
        finally:
            auth_ctx.reset(token)

    async def route(self, row: GoldenEntry) -> str:
        """Run the real ``route_query`` node (rules first, ``MockLLM`` fallback) for *row*."""
        from app.agent.graph import AgentDeps
        from app.agent.nodes.route_query import make_route_query
        from app.providers.llm.mock import MockLLM

        sm = self._sessionmaker_for_loop()
        deps = AgentDeps(
            llm=MockLLM(ttft_ms=0, token_delay_ms=0),
            retrieval=RetrievalService(
                embedder=self.embedder,
                reranker=self.reranker,
                repo_factory=repo_factory_from_sessionmaker(sm),
                cache=None,
                settings=self.settings,
            ),
            session_factory=sm,
            settings=self.settings,
        )
        token = set_auth_context(
            AuthContext(sub="eval", tenant_id=row.tenant_id, roles=frozenset(row.roles))
        )
        try:
            out = await make_route_query(deps)({"question": row.query, "tenant_id": row.tenant_id})
        finally:
            auth_ctx.reset(token)
        return INTENT_TO_TOOL[out["intent"]]

    def close(self) -> None:
        self.sync_engine.dispose()
        base_sync = make_url(self.settings.DATABASE_URL_SYNC)
        admin = create_engine(base_sync, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as conn:
                conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d"
                    ),
                    {"d": self.db_name},
                )
                conn.execute(text(f'DROP DATABASE IF EXISTS "{self.db_name}"'))
        finally:
            admin.dispose()

    def __exit__(self, *_: object) -> None:
        self.close()


def create_demo_corpus_harness() -> DemoCorpusHarness:
    """Create a temporary migrated DB, seed tenants, and ingest all 10 demo PDFs."""
    base_settings = get_settings()
    settings = base_settings.model_copy(
        update={
            "EMBEDDING_PROVIDER": "local",
            "EMBEDDING_DIM": 384,
            "RERANKER_PROVIDER": "cross_encoder",
            "CACHE_ENABLED": False,
        }
    )

    sync_url = make_url(settings.DATABASE_URL_SYNC)
    async_url = make_url(settings.DATABASE_URL_ASYNC)
    db_name = f"rag_eval_{uuid.uuid4().hex[:12]}"

    admin = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        admin.dispose()

    eval_sync = sync_url.set(database=db_name).render_as_string(hide_password=False)
    eval_async = async_url.set(database=db_name).render_as_string(hide_password=False)

    sync_engine = build_sync_engine(eval_sync)
    try:
        command.upgrade(_alembic_config(eval_sync), "head")

        manifest = load_manifest()
        session_factory = sessionmaker(sync_engine, expire_on_commit=False)
        embedder = LocalSentenceTransformerEmbedder(
            model_name=settings.EMBEDDING_MODEL,
            dim=settings.EMBEDDING_DIM,
            query_prefix=settings.EMBEDDING_QUERY_PREFIX,
            batch_size=settings.EMBED_BATCH_SIZE,
            device="cpu",
        )
        reranker = CrossEncoderReranker(
            model_name=settings.RERANKER_MODEL,
            device="cpu",
        )
        storage = cast("S3Storage", _LocalDemoStorage(REPO_ROOT))

        with session_factory() as session:
            for tenant_id, name in TENANT_NAMES.items():
                session.add(Tenant(id=tenant_id, name=name))
            session.commit()

        for doc in manifest["documents"]:
            pdf_path = REPO_ROOT / doc["path"]
            size_bytes = pdf_path.stat().st_size
            doc_id = uuid.uuid4()
            job_id = uuid.uuid4()
            with session_factory() as session:
                session.add(
                    Document(
                        id=doc_id,
                        tenant_id=doc["tenant_id"],
                        slug=doc["slug"],
                        title=doc["title"],
                        filename=doc["filename"],
                        content_type="application/pdf",
                        size_bytes=size_bytes,
                        sha256=doc["sha256"],
                        s3_key=doc["path"],
                        allowed_roles=list(doc["allowed_roles"]),
                        uploaded_by="eval-harness",
                    )
                )
                session.add(
                    IngestionJob(
                        id=job_id,
                        tenant_id=doc["tenant_id"],
                        document_id=doc_id,
                        status="PROCESSING",
                    )
                )
                session.commit()

            ok = process_job(session_factory, storage, embedder, job_id)
            if not ok:
                raise RuntimeError(f"Ingestion failed for demo document {doc['slug']}")

        return DemoCorpusHarness(
            db_name=db_name,
            sync_url=eval_sync,
            async_url=eval_async,
            sync_engine=sync_engine,
            embedder=embedder,
            reranker=reranker,
            settings=settings,
            manifest=manifest,
        )
    except Exception:
        sync_engine.dispose()
        admin = create_engine(sync_url, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as conn:
                conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d"
                    ),
                    {"d": db_name},
                )
                conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        finally:
            admin.dispose()
        raise
