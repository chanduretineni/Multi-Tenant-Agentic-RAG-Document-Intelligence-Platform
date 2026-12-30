from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agent.schemas import StatsMetric
from app.agent.tools.metadata_tool import tenant_stats
from app.cache.redis_client import get_async_redis, get_sync_redis
from app.cache.retrieval_cache import RetrievalCache
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import Forbidden, Unauthenticated, ValidationFailed
from tests.integration.retrieval_helpers import insert_doc, text_vec

pytestmark = pytest.mark.integration

SETTINGS = get_settings()


class SpyCache(RetrievalCache):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.set_metrics: list[str] = []
        self.get_metrics: list[str] = []

    async def get_stats(self, tenant_id: str, roles: frozenset[str], metric: str) -> Any | None:
        self.get_metrics.append(metric)
        return await super().get_stats(tenant_id, roles, metric)

    async def set_stats(
        self, tenant_id: str, roles: frozenset[str], metric: str, value: Any
    ) -> None:
        self.set_metrics.append(metric)
        await super().set_stats(tenant_id, roles, metric, value)


@pytest.fixture
def tenant() -> Iterator[str]:
    name = f"meta_{uuid.uuid4().hex[:8]}"
    yield name
    client = get_sync_redis(SETTINGS)
    for key in client.scan_iter(f"rag:{name}*"):
        client.delete(key)
    client.close()
    auth_ctx.set(None)


@pytest.fixture
async def cache() -> AsyncIterator[SpyCache]:
    client = get_async_redis(SETTINGS)
    yield SpyCache(client)
    await client.aclose()


@pytest.fixture
async def session(async_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(async_engine, expire_on_commit=False)() as s:
        yield s


def _as(tenant_id: str, *roles: str, sub: str = "tester") -> None:
    set_auth_context(AuthContext(sub=sub, tenant_id=tenant_id, roles=frozenset(roles)))


def _seed(engine: Engine, tenant_id: str) -> None:
    insert_doc(
        engine,
        tenant=tenant_id,
        slug="handbook",
        roles=["employee", "hr_admin"],
        chunks=[("a", text_vec("a")), ("b", text_vec("b"))],
    )
    insert_doc(
        engine,
        tenant=tenant_id,
        slug="hr-only",
        roles=["hr_admin"],
        chunks=[("c", text_vec("c"))],
    )
    other = f"{tenant_id}_x"
    insert_doc(
        engine, tenant=other, slug="foreign", roles=["employee"], chunks=[("d", text_vec("d"))]
    )


def _add_job(engine: Engine, tenant_id: str, status: str) -> None:
    with engine.begin() as conn:
        doc_id = conn.execute(
            text("SELECT id FROM documents WHERE tenant_id = :t AND slug = 'handbook'"),
            {"t": tenant_id},
        ).scalar_one()
        conn.execute(
            text("INSERT INTO ingestion_jobs (tenant_id, document_id, status) VALUES (:t, :d, :s)"),
            {"t": tenant_id, "d": doc_id, "s": status},
        )


async def test_counts_respect_tenant_and_role_acl(
    tenant: str, sync_engine: Engine, session: AsyncSession
) -> None:
    _seed(sync_engine, tenant)
    _as(tenant, "employee")
    assert (await tenant_stats(session, StatsMetric.document_count, SETTINGS))["value"] == 1
    assert (await tenant_stats(session, StatsMetric.chunk_count, SETTINGS))["value"] == 2
    by_type = await tenant_stats(session, StatsMetric.documents_by_type, SETTINGS)
    assert by_type["value"] == {"text/markdown": 1}
    recent = await tenant_stats(session, StatsMetric.recent_documents, SETTINGS)
    assert [d["slug"] for d in recent["value"]] == ["handbook"]

    _as(tenant, "employee", "hr_admin")
    assert (await tenant_stats(session, StatsMetric.document_count, SETTINGS))["value"] == 2
    assert (await tenant_stats(session, StatsMetric.chunk_count, SETTINGS))["value"] == 3
    recent = await tenant_stats(session, StatsMetric.recent_documents, SETTINGS)
    assert {d["slug"] for d in recent["value"]} == {"handbook", "hr-only"}

    _as(f"{tenant}_x", "employee")
    assert (await tenant_stats(session, StatsMetric.document_count, SETTINGS))["value"] == 1
    assert (await tenant_stats(session, StatsMetric.chunk_count, SETTINGS))["value"] == 1


async def test_job_counts_require_upload_role_and_are_tenant_scoped(
    tenant: str, sync_engine: Engine, session: AsyncSession
) -> None:
    _seed(sync_engine, tenant)
    _add_job(sync_engine, tenant, "COMPLETED")
    _as(tenant, "employee")
    with pytest.raises(Forbidden):
        await tenant_stats(session, StatsMetric.ingestion_job_status_counts, SETTINGS)

    _as(tenant, "hr_admin")
    result = await tenant_stats(session, StatsMetric.ingestion_job_status_counts, SETTINGS)
    assert result["value"] == {"COMPLETED": 1}

    _as(f"{tenant}_x", "hr_admin")
    result = await tenant_stats(session, StatsMetric.ingestion_job_status_counts, SETTINGS)
    assert result["value"] == {}


async def test_metric_outside_enum_is_rejected(tenant: str, session: AsyncSession) -> None:
    _as(tenant, "employee")
    for bad in ("document_count", "x'; DROP TABLE chunks; --", None):
        with pytest.raises(ValidationFailed):
            await tenant_stats(session, cast(StatsMetric, bad), SETTINGS)


async def test_no_auth_context_raises(session: AsyncSession) -> None:

    auth_ctx.set(None)
    with pytest.raises(Unauthenticated):
        await tenant_stats(session, StatsMetric.document_count, SETTINGS)


async def test_cacheable_metrics_use_cache_and_job_counts_never(
    tenant: str, sync_engine: Engine, session: AsyncSession, cache: SpyCache
) -> None:
    _seed(sync_engine, tenant)
    _add_job(sync_engine, tenant, "COMPLETED")
    _as(tenant, "employee", "hr_admin")

    first = await tenant_stats(session, StatsMetric.document_count, SETTINGS, cache)
    assert first["value"] == 2 and cache.set_metrics == ["document_count"]

    # Change the DB behind the cache: the cached value is served within the 60s TTL.
    insert_doc(
        sync_engine, tenant=tenant, slug="new", roles=["employee"], chunks=[("e", text_vec("e"))]
    )
    second = await tenant_stats(session, StatsMetric.document_count, SETTINGS, cache)
    assert second["value"] == 2 and cache.set_metrics == ["document_count"]

    for metric in (
        StatsMetric.chunk_count,
        StatsMetric.documents_by_type,
        StatsMetric.recent_documents,
    ):
        await tenant_stats(session, metric, SETTINGS, cache)
    assert {m for m in cache.set_metrics} == {
        "document_count",
        "chunk_count",
        "documents_by_type",
        "recent_documents",
    }

    cache.get_metrics.clear()
    cache.set_metrics.clear()
    jobs = await tenant_stats(session, StatsMetric.ingestion_job_status_counts, SETTINGS, cache)
    assert jobs["value"] == {"COMPLETED": 1}
    assert cache.get_metrics == [] and cache.set_metrics == []
    client = get_sync_redis(SETTINGS)
    try:
        assert list(client.scan_iter(f"rag:{tenant}:*:stats:ingestion_job_status_counts")) == []
    finally:
        client.close()
