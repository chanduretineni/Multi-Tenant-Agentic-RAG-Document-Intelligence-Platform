from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.auth.jwt_auth import issue_jwt
from app.cache.rate_limiter import TokenBucketLimiter, bucket_key
from app.cache.redis_client import get_async_redis, get_sync_redis
from app.config import Settings, get_settings
from app.core.errors import UpstreamUnavailable
from app.main import create_app
from app.providers.rerank.mock import MockReranker
from tests.integration.retrieval_helpers import mock_embedder

pytestmark = pytest.mark.integration


def _settings(
    capacity: int, refill: float, *, fail_open: bool = True, redis_url: str | None = None
) -> Settings:
    update: dict[str, object] = {
        "RATE_LIMIT_CAPACITY": capacity,
        "RATE_LIMIT_REFILL_PER_SEC": refill,
        "RATE_LIMIT_FAIL_OPEN": fail_open,
    }
    if redis_url:
        update["REDIS_CACHE_URL"] = redis_url
    return get_settings().model_copy(update=update)


@pytest.fixture
def tenant() -> Iterator[str]:
    name = f"rl_{uuid.uuid4().hex[:8]}"
    yield name
    client = get_sync_redis(get_settings())
    for key in client.scan_iter(f"rl:{name}*"):
        client.delete(key)
    client.close()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = get_async_redis(get_settings())
    yield client
    await client.aclose()


async def test_sequential_drain_then_deny(redis: Redis, tenant: str) -> None:
    limiter = TokenBucketLimiter(redis, _settings(5, 0.001))
    results = [await limiter.acquire(tenant, 1) for _ in range(5)]
    assert all(r.allowed for r in results)
    assert [r.remaining for r in results] == [4, 3, 2, 1, 0]
    denied = await limiter.acquire(tenant, 1)
    assert not denied.allowed
    assert denied.retry_after_ms > 0


async def test_refill_after_sleep(redis: Redis, tenant: str) -> None:
    limiter = TokenBucketLimiter(redis, _settings(10, 20.0))
    assert (await limiter.acquire(tenant, 10)).allowed
    assert not (await limiter.acquire(tenant, 3)).allowed
    await asyncio.sleep(0.4)  # ~8 tokens refilled
    assert (await limiter.acquire(tenant, 3)).allowed


async def test_retry_after_matches_bucket_state(redis: Redis, tenant: str) -> None:
    refill = 2.0
    limiter = TokenBucketLimiter(redis, _settings(5, refill))
    assert (await limiter.acquire(tenant, 5)).allowed
    denied = await limiter.acquire(tenant, 1)
    assert not denied.allowed
    tokens = float(str(await redis.hget(bucket_key(tenant), "tokens")))  # type: ignore[misc]
    expected = math.ceil((1 - tokens) / refill * 1000)
    assert abs(denied.retry_after_ms - expected) <= 1
    assert 0 < denied.retry_after_ms <= 500


async def test_bucket_key_ttl_is_twice_full_refill_time(redis: Redis, tenant: str) -> None:
    limiter = TokenBucketLimiter(redis, _settings(20, 4.0))
    await limiter.acquire(tenant, 1)
    ttl_ms = await redis.pttl(bucket_key(tenant))
    assert 0 < ttl_ms <= math.ceil(20 / 4.0) * 2 * 1000


async def test_concurrent_acquires_never_exceed_capacity(redis: Redis, tenant: str) -> None:
    limiter = TokenBucketLimiter(redis, _settings(50, 0.001))
    results = await asyncio.gather(*(limiter.acquire(tenant, 1) for _ in range(200)))
    assert sum(r.allowed for r in results) == 50


async def test_tenants_have_independent_buckets(redis: Redis, tenant: str) -> None:
    limiter = TokenBucketLimiter(redis, _settings(2, 0.001))
    a, b = f"{tenant}_a", f"{tenant}_b"
    assert (await limiter.acquire(a, 2)).allowed
    assert not (await limiter.acquire(a, 1)).allowed
    assert (await limiter.acquire(b, 2)).allowed


async def test_redis_down_fail_open_allows(tenant: str) -> None:
    settings = _settings(5, 1.0, fail_open=True, redis_url="redis://127.0.0.1:1/1")
    dead = get_async_redis(settings)
    try:
        result = await TokenBucketLimiter(dead, settings).acquire(tenant, 1)
    finally:
        await dead.aclose()
    assert result.allowed


async def test_redis_down_fail_closed_raises(tenant: str) -> None:
    settings = _settings(5, 1.0, fail_open=False, redis_url="redis://127.0.0.1:1/1")
    dead = get_async_redis(settings)
    try:
        with pytest.raises(UpstreamUnavailable):
            await TokenBucketLimiter(dead, settings).acquire(tenant, 1)
    finally:
        await dead.aclose()


async def test_api_returns_429_with_retry_after(
    async_engine: AsyncEngine, redis: Redis, tenant: str
) -> None:
    settings = get_settings()
    capacity = 5
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sm)
    app.state.embedder = mock_embedder()
    app.state.reranker = MockReranker()
    app.state.rate_limiter = TokenBucketLimiter(redis, _settings(capacity, 0.5))
    jwt = issue_jwt(tenant_id=tenant, sub="u", roles=["employee"], ttl_minutes=5, settings=settings)
    headers = {"Authorization": f"Bearer {jwt}"}
    body = {"query": "password", "mode": "hybrid"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        unauth = await client.post("/api/v1/retrieval/search", json=body)
        assert unauth.status_code == 401
        assert await redis.exists(bucket_key(tenant)) == 0

        last = None
        for _ in range(capacity + 5):
            last = await client.post("/api/v1/retrieval/search", headers=headers, json=body)
            if last.status_code == 429:
                break
            assert last.status_code == 200
            assert "x-ratelimit-remaining" in last.headers
        assert last is not None and last.status_code == 429
        retry_after = last.headers["retry-after"]
        assert retry_after.isdigit() and int(retry_after) >= 1
        assert last.headers["x-ratelimit-remaining"] == "0"
        assert last.json()["error"]["code"] == "rate_limited"
