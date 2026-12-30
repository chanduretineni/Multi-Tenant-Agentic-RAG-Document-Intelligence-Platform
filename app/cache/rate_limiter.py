"""Per-tenant atomic token-bucket rate limiter backed by a Redis Lua script (`01 §5.1`)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from redis.exceptions import RedisError

from app.config import Settings, get_settings
from app.core.errors import UpstreamUnavailable

if TYPE_CHECKING:
    from redis.asyncio import Redis

logger = structlog.get_logger(__name__)

_SCRIPT_PATH = Path(__file__).parent / "lua" / "token_bucket.lua"


@dataclass(frozen=True, slots=True)
class LimitResult:
    allowed: bool
    remaining: int
    retry_after_ms: int


def bucket_key(tenant_id: str) -> str:
    return f"rl:{tenant_id}"


class TokenBucketLimiter:
    def __init__(self, redis: Redis, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._script = redis.register_script(_SCRIPT_PATH.read_text(encoding="utf-8"))

    async def acquire(self, tenant_id: str, cost: int) -> LimitResult:
        s = self._settings
        ttl_ms = math.ceil(s.RATE_LIMIT_CAPACITY / s.RATE_LIMIT_REFILL_PER_SEC) * 2 * 1000
        try:
            allowed, remaining, retry_ms = await self._script(
                keys=[bucket_key(tenant_id)],
                args=[s.RATE_LIMIT_CAPACITY, s.RATE_LIMIT_REFILL_PER_SEC, cost, ttl_ms],
            )
        except (RedisError, OSError) as exc:
            if s.RATE_LIMIT_FAIL_OPEN:
                logger.warning("rate_limiter_unavailable", tenant_id=tenant_id, error=str(exc))
                return LimitResult(allowed=True, remaining=s.RATE_LIMIT_CAPACITY, retry_after_ms=0)
            raise UpstreamUnavailable("Rate limiter unavailable") from exc
        return LimitResult(
            allowed=bool(int(allowed)), remaining=int(remaining), retry_after_ms=int(retry_ms)
        )
