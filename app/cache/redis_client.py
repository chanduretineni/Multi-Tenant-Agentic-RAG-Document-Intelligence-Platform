"""Redis clients for the application keyspace (db 1).

`redis.asyncio` is imported lazily inside `get_async_redis` so the sync side (`app/worker`,
`app/ingestion`), which only needs `get_sync_redis`, never pulls in the asyncio client.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import redis

if TYPE_CHECKING:
    from redis.asyncio import Redis as AsyncRedis

    from app.config import Settings

# Short timeouts so Redis trouble degrades fast instead of stalling requests.
SOCKET_TIMEOUT_S = 0.25


def get_async_redis(settings: Settings) -> AsyncRedis:
    import redis.asyncio as aioredis

    client: AsyncRedis = aioredis.Redis.from_url(
        settings.REDIS_CACHE_URL,
        decode_responses=True,
        socket_timeout=SOCKET_TIMEOUT_S,
        socket_connect_timeout=SOCKET_TIMEOUT_S,
    )
    return client


def get_sync_redis(settings: Settings) -> redis.Redis:
    return redis.Redis.from_url(
        settings.REDIS_CACHE_URL,
        decode_responses=True,
        socket_timeout=SOCKET_TIMEOUT_S,
        socket_connect_timeout=SOCKET_TIMEOUT_S,
    )
