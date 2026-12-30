"""Tenant cache invalidation (sync only: used by the worker, reconciler and scripts)."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import structlog

from app.cache.redis_client import get_sync_redis
from app.config import get_settings

if TYPE_CHECKING:
    import redis

logger = structlog.get_logger(__name__)


def tenant_version_key(tenant_id: str) -> str:
    return f"rag:{tenant_id}:ver"


def invalidate_tenant_cache_sync(redis_sync: redis.Redis, tenant_id: str) -> int:
    """`INCR rag:{tenant}:ver`; every cache key embeds the version, so old entries go stale."""
    return cast(int, redis_sync.incr(tenant_version_key(tenant_id)))


def invalidate_tenant_cache(tenant_id: str) -> None:
    """Bump the tenant version on a short-lived sync client. Raises on Redis errors."""
    client = get_sync_redis(get_settings())
    try:
        version = invalidate_tenant_cache_sync(client, tenant_id)
    finally:
        client.close()
    logger.info("tenant_cache_invalidated", tenant_id=tenant_id, version=version)
