from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import Settings
from app.main import create_app
from app.providers.embeddings.mock import MockEmbedder
from app.providers.errors import StartupCheckError
from app.providers.startup_checks import (
    run_startup_checks_async,
    run_startup_checks_sync,
    verify_embedding_dim,
    verify_embedding_dim_async,
    verify_embedding_model_consistency,
)

pytestmark = pytest.mark.integration


def test_startup_checks_sync_matching_dim_passes(
    sync_engine: Engine,
) -> None:
    settings = Settings(
        EMBEDDING_DIM=384,
        EMBEDDING_MODEL="mock-384",
        EMBEDDING_PROVIDER="mock",
    )
    embedder = MockEmbedder(model_name="mock-384", dim=384)
    run_startup_checks_sync(engine=sync_engine, embedder=embedder, settings=settings)


@pytest.mark.asyncio
async def test_startup_checks_async_matching_dim_passes(
    async_engine: AsyncEngine,
) -> None:
    settings = Settings(
        EMBEDDING_DIM=384,
        EMBEDDING_MODEL="mock-384",
        EMBEDDING_PROVIDER="mock",
    )
    embedder = MockEmbedder(model_name="mock-384", dim=384)
    await run_startup_checks_async(engine=async_engine, embedder=embedder, settings=settings)


def test_startup_checks_sync_dim_mismatch_raises(
    sync_engine: Engine,
) -> None:
    settings = Settings(
        EMBEDDING_DIM=1536,
        EMBEDDING_MODEL="mock-1536",
        EMBEDDING_PROVIDER="mock",
    )
    embedder = MockEmbedder(model_name="mock-1536", dim=1536)
    with sync_engine.connect() as conn:
        with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
            verify_embedding_dim(embedder, conn, settings)


@pytest.mark.asyncio
async def test_startup_checks_async_dim_mismatch_raises(
    async_engine: AsyncEngine,
) -> None:
    settings = Settings(
        EMBEDDING_DIM=1536,
        EMBEDDING_MODEL="mock-1536",
        EMBEDDING_PROVIDER="mock",
    )
    embedder = MockEmbedder(model_name="mock-1536", dim=1536)
    async with async_engine.connect() as conn:
        with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
            await verify_embedding_dim_async(embedder, conn, settings)


def test_model_consistency_strict_mode(
    sync_engine: Engine,
) -> None:
    tenant_id = f"tenant_{uuid.uuid4().hex[:8]}"
    doc_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:t, 'Test Tenant')"),
            {"t": tenant_id},
        )
        insert_doc_sql = (
            "INSERT INTO documents (id, tenant_id, slug, title, filename, content_type, "
            "size_bytes, sha256, s3_key, allowed_roles, uploaded_by) "
            "VALUES (:id, :t, 'test-slug', 'Test Doc', 'test.pdf', 'application/pdf', "
            "100, :sha, 'k', '{\"employee\"}', 'alice')"
        )
        conn.execute(
            text(insert_doc_sql),
            {"id": doc_id, "t": tenant_id, "sha": "a" * 64},
        )
        dummy_vec = "[" + ",".join(["0.0"] * 384) + "]"
        insert_chunk_sql = (
            "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, page_start, "
            "page_end, section_path, content, token_estimate, embedding, embedding_model) "
            "VALUES (:t, :d, '{\"employee\"}', 0, 1, 1, '', 'content', 10, "
            "CAST(:vec AS vector), 'old-model-v1')"
        )
        conn.execute(
            text(insert_chunk_sql),
            {"t": tenant_id, "d": doc_id, "vec": dummy_vec},
        )

    active_embedder = MockEmbedder(model_name="active-model-v2", dim=384)

    # In strict mode, mismatch must fail
    with sync_engine.connect() as conn:
        with pytest.raises(StartupCheckError, match="embedding model mismatch"):
            verify_embedding_model_consistency(conn, active_embedder, strict=True)

    # In non-strict mode, passes
    with sync_engine.connect() as conn:
        verify_embedding_model_consistency(conn, active_embedder, strict=False)

    # When active model matches stored model, strict mode passes
    matching_embedder = MockEmbedder(model_name="old-model-v1", dim=384)
    with sync_engine.connect() as conn:
        verify_embedding_model_consistency(conn, matching_embedder, strict=True)


@pytest.mark.asyncio
async def test_app_lifespan_startup_check(
    async_engine: AsyncEngine,
) -> None:
    session_maker = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: session_maker)

    # Exercise lifespan
    async with app.router.lifespan_context(app):
        assert hasattr(app.state, "embedder")
        assert app.state.embedder.dim == 384
