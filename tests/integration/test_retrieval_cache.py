from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import redis as redis_lib
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.cache.invalidation import invalidate_tenant_cache_sync
from app.cache.redis_client import get_async_redis, get_sync_redis
from app.cache.retrieval_cache import STATS_TTL_SECONDS, RetrievalCache
from app.config import Settings, get_settings
from app.core.context import AuthContext, set_auth_context
from app.providers.embeddings.mock import MockEmbedder
from app.providers.rerank.mock import MockReranker
from app.retrieval.schemas import RetrievalMode
from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker
from tests.integration.retrieval_helpers import dim, insert_doc, text_vec

pytestmark = pytest.mark.integration

EMPLOYEE = frozenset({"employee"})
EMPLOYEE_LEGAL = frozenset({"employee", "legal"})
HANDBOOK = "passwords must be rotated every 90 days"
LEGAL_ONLY = "contract termination requires thirty days notice"
MODE = RetrievalMode.hybrid


class CountingEmbedder(MockEmbedder):
    def __init__(self, dim: int) -> None:
        super().__init__(dim=dim)
        self.query_calls = 0

    def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        return super().embed_query(text)


def _cleanup(prefix: str) -> None:
    client = get_sync_redis(get_settings())
    for key in client.scan_iter(f"rag:{prefix}*"):
        client.delete(key)
    client.close()


@pytest.fixture
def tenant() -> Iterator[str]:
    name = f"cache_{uuid.uuid4().hex[:8]}"
    yield name
    _cleanup(name)


@pytest.fixture
def sync_redis() -> Iterator[redis_lib.Redis]:
    client = get_sync_redis(get_settings())
    yield client
    client.close()


@pytest.fixture
async def cache() -> AsyncIterator[RetrievalCache]:
    client = get_async_redis(get_settings())
    yield RetrievalCache(client)
    await client.aclose()


def _service(
    async_engine: AsyncEngine,
    cache: RetrievalCache | None,
    embedder: MockEmbedder | None = None,
    settings: Settings | None = None,
) -> RetrievalService:
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    return RetrievalService(
        embedder=embedder or MockEmbedder(dim=dim()),
        reranker=MockReranker(),
        repo_factory=repo_factory_from_sessionmaker(sm),
        cache=cache,
        settings=settings or get_settings(),
    )


def _as(tenant_id: str, roles: frozenset[str]) -> None:
    set_auth_context(AuthContext(sub="tester", tenant_id=tenant_id, roles=roles))


def _seed(engine: Engine, tenant_id: str) -> None:
    insert_doc(
        engine,
        tenant=tenant_id,
        slug="handbook",
        roles=["employee", "legal"],
        chunks=[(HANDBOOK, text_vec(HANDBOOK))],
    )
    insert_doc(
        engine,
        tenant=tenant_id,
        slug="legal-memo",
        roles=["legal"],
        chunks=[(LEGAL_ONLY, text_vec(LEGAL_ONLY))],
    )


async def test_hit_miss_sequence_serves_second_search_from_redis(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine, cache: RetrievalCache
) -> None:
    _seed(sync_engine, tenant)
    embedder = CountingEmbedder(dim())
    service = _service(async_engine, cache, embedder)
    _as(tenant, EMPLOYEE)

    first = await service.search(HANDBOOK, MODE, 5)
    second = await service.search(f"  {HANDBOOK.upper()} ", MODE, 5)  # normalizes to same key

    assert first.cache_hit is False and second.cache_hit is True
    assert first.hits and second.hits == first.hits
    assert embedder.query_calls == 1  # lookup happens before embedding

    other_k = await service.search(HANDBOOK, MODE, 3)
    assert other_k.cache_hit is False  # k is part of the key


async def test_use_cache_false_and_cache_disabled_bypass(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine, cache: RetrievalCache
) -> None:
    _seed(sync_engine, tenant)
    _as(tenant, EMPLOYEE)
    service = _service(async_engine, cache)
    await service.search(HANDBOOK, MODE, 5)  # populate

    bypass = await service.search(HANDBOOK, MODE, 5, use_cache=False)
    assert bypass.cache_hit is False

    disabled = _service(
        async_engine, cache, settings=get_settings().model_copy(update={"CACHE_ENABLED": False})
    )
    assert (await disabled.search(HANDBOOK, MODE, 5)).cache_hit is False


async def test_version_bump_invalidates_and_new_content_is_visible(
    tenant: str,
    sync_engine: Engine,
    async_engine: AsyncEngine,
    cache: RetrievalCache,
    sync_redis: redis_lib.Redis,
) -> None:
    _seed(sync_engine, tenant)
    service = _service(async_engine, cache)
    _as(tenant, EMPLOYEE)
    query = "quarterly parking allocation"
    before = await service.search(query, MODE, 10)
    assert (await service.search(query, MODE, 10)).cache_hit is True

    new_text = "parking spaces are allocated quarterly"
    insert_doc(
        sync_engine,
        tenant=tenant,
        slug="parking",
        roles=["employee"],
        chunks=[(new_text, text_vec(new_text))],
    )
    stale = await service.search(query, MODE, 10)
    assert stale.cache_hit is True  # nothing invalidated yet
    assert all(h.doc_slug != "parking" for h in stale.hits)

    assert invalidate_tenant_cache_sync(sync_redis, tenant) == 1
    assert await cache.get_version(tenant) == 1

    after = await service.search(query, MODE, 10)
    assert after.cache_hit is False
    assert any(h.doc_slug == "parking" for h in after.hits)
    assert len(after.hits) > len(before.hits)


async def test_role_sets_never_share_entries(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine, cache: RetrievalCache
) -> None:
    _seed(sync_engine, tenant)
    service = _service(async_engine, cache)

    key_a = cache.build_key(tenant, 0, EMPLOYEE, MODE.value, 5, LEGAL_ONLY)
    key_b = cache.build_key(tenant, 0, EMPLOYEE_LEGAL, MODE.value, 5, LEGAL_ONLY)
    assert key_a != key_b

    _as(tenant, EMPLOYEE)
    employee = await service.search(LEGAL_ONLY, MODE, 5)
    _as(tenant, EMPLOYEE_LEGAL)
    legal = await service.search(LEGAL_ONLY, MODE, 5)
    assert legal.cache_hit is False  # the employee entry was not reused
    assert {h.doc_slug for h in employee.hits} == {"handbook"}
    assert "legal-memo" in {h.doc_slug for h in legal.hits}

    _as(tenant, EMPLOYEE)
    again = await service.search(LEGAL_ONLY, MODE, 5)
    assert again.cache_hit is True
    assert all(h.doc_slug != "legal-memo" for h in again.hits)


async def test_tenants_never_share_entries(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine, cache: RetrievalCache
) -> None:
    other = f"{tenant}_b"
    _seed(sync_engine, tenant)
    insert_doc(
        sync_engine,
        tenant=other,
        slug="other-handbook",
        roles=["employee"],
        chunks=[(HANDBOOK, text_vec(HANDBOOK))],
    )
    service = _service(async_engine, cache)
    try:
        _as(tenant, EMPLOYEE)
        mine = await service.search(HANDBOOK, MODE, 5)
        _as(other, EMPLOYEE)
        theirs = await service.search(HANDBOOK, MODE, 5)
        assert theirs.cache_hit is False
        assert {h.doc_slug for h in mine.hits} == {"handbook"}
        assert {h.doc_slug for h in theirs.hits} == {"other-handbook"}
        assert cache.build_key(tenant, 0, EMPLOYEE, "hybrid", 5, "q") != cache.build_key(
            other, 0, EMPLOYEE, "hybrid", 5, "q"
        )
    finally:
        _cleanup(other)


async def test_redis_down_degrades_to_uncached_search(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine
) -> None:
    _seed(sync_engine, tenant)
    dead_settings = get_settings().model_copy(update={"REDIS_CACHE_URL": "redis://127.0.0.1:1/1"})
    client = get_async_redis(dead_settings)
    try:
        service = _service(async_engine, RetrievalCache(client))
        _as(tenant, EMPLOYEE)
        for _ in range(2):
            result = await service.search(HANDBOOK, MODE, 5)
            assert result.cache_hit is False
            assert result.hits
    finally:
        await client.aclose()


async def test_redis_errors_are_swallowed(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine
) -> None:
    class BrokenRedis:
        async def get(self, *args: Any, **kwargs: Any) -> Any:
            raise redis_lib.ConnectionError("boom")

        async def set(self, *args: Any, **kwargs: Any) -> Any:
            raise redis_lib.TimeoutError("boom")

    broken = RetrievalCache(BrokenRedis())  # type: ignore[arg-type]
    assert await broken.get(tenant, EMPLOYEE, "hybrid", 5, "q") is None
    await broken.set(tenant, EMPLOYEE, "hybrid", 5, "q", [])
    assert await broken.get_stats(tenant, EMPLOYEE, "document_count") is None
    await broken.set_stats(tenant, EMPLOYEE, "document_count", 3)

    _seed(sync_engine, tenant)
    _as(tenant, EMPLOYEE)
    result = await _service(async_engine, broken).search(HANDBOOK, MODE, 5)
    assert result.cache_hit is False and result.hits


async def test_ttl_jitter_within_ten_percent(
    tenant: str, sync_engine: Engine, async_engine: AsyncEngine, cache: RetrievalCache
) -> None:
    base = get_settings().CACHE_TTL_SECONDS
    ttls = {cache._ttl() for _ in range(500)}
    assert all(base * 0.9 - 1 <= t <= base * 1.1 + 1 for t in ttls)
    assert len(ttls) > 1  # actually jittered

    _seed(sync_engine, tenant)
    _as(tenant, EMPLOYEE)
    await _service(async_engine, cache).search(HANDBOOK, MODE, 5)
    client = get_sync_redis(get_settings())
    try:
        keys = list(client.scan_iter(f"rag:{tenant}:v0:*"))
        assert len(keys) == 1
        ttl = client.ttl(keys[0])
        assert base * 0.9 - 1 <= ttl <= base * 1.1 + 1
    finally:
        client.close()


async def test_stats_helpers_roundtrip_with_60s_ttl(
    tenant: str, cache: RetrievalCache, sync_redis: redis_lib.Redis
) -> None:
    assert await cache.get_stats(tenant, EMPLOYEE, "document_count") is None
    await cache.set_stats(tenant, EMPLOYEE, "document_count", {"count": 7})
    assert await cache.get_stats(tenant, EMPLOYEE, "document_count") == {"count": 7}
    assert await cache.get_stats(tenant, EMPLOYEE_LEGAL, "document_count") is None

    key = cache.build_stats_key(tenant, 0, EMPLOYEE, "document_count")
    assert key.startswith(f"rag:{tenant}:v0:") and key.endswith(":stats:document_count")
    assert 0 < int(sync_redis.ttl(key)) <= STATS_TTL_SECONDS  # type: ignore[arg-type]

    invalidate_tenant_cache_sync(sync_redis, tenant)
    assert await cache.get_stats(tenant, EMPLOYEE, "document_count") is None
