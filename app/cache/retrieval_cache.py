"""Version-keyed cache-aside for retrieval results and read-only stats (`01 §5`, ADR-3)."""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar

import structlog
from pydantic import TypeAdapter

from app.cache.invalidation import tenant_version_key
from app.config import Settings, get_settings
from app.core.hashing import normalize_query, roles_hash
from app.retrieval.schemas import RetrievalHit

if TYPE_CHECKING:
    from redis.asyncio import Redis

logger = structlog.get_logger(__name__)

STATS_TTL_SECONDS = 60
_HITS = TypeAdapter(list[RetrievalHit])
_T = TypeVar("_T")


class RetrievalCache:
    """Implements `RetrievalCachePort`. Every Redis error is logged and treated as a miss."""

    def __init__(self, redis: Redis, settings: Settings | None = None) -> None:
        self._redis = redis
        self._settings = settings or get_settings()

    async def get_version(self, tenant_id: str) -> int:
        raw = await self._redis.get(tenant_version_key(tenant_id))
        return int(raw) if raw is not None else 0

    @staticmethod
    def _prefix(tenant_id: str, version: int, roles: frozenset[str]) -> str:
        return f"rag:{tenant_id}:v{version}:{roles_hash(roles)[:8]}"

    @classmethod
    def build_key(
        cls, tenant_id: str, version: int, roles: frozenset[str], mode: str, k: int, query: str
    ) -> str:
        qsha16 = hashlib.sha256(normalize_query(query).encode("utf-8")).hexdigest()[:16]
        return f"{cls._prefix(tenant_id, version, roles)}:{mode}:{k}:{qsha16}"

    @classmethod
    def build_stats_key(
        cls, tenant_id: str, version: int, roles: frozenset[str], metric: str
    ) -> str:
        return f"{cls._prefix(tenant_id, version, roles)}:stats:{metric}"

    def _ttl(self) -> int:
        return max(1, round(self._settings.CACHE_TTL_SECONDS * random.uniform(0.9, 1.1)))  # noqa: S311

    async def _guard(self, op: str, call: Callable[[], Awaitable[_T]]) -> _T | None:
        try:
            return await call()
        except Exception as exc:
            logger.warning("cache_unavailable", op=op, error=str(exc))
            return None

    async def get(
        self, tenant_id: str, roles: frozenset[str], mode: str, k: int, query: str
    ) -> list[RetrievalHit] | None:
        async def _get() -> list[RetrievalHit] | None:
            version = await self.get_version(tenant_id)
            raw = await self._redis.get(self.build_key(tenant_id, version, roles, mode, k, query))
            return _HITS.validate_json(raw) if raw is not None else None

        return await self._guard("get", _get)

    async def set(
        self,
        tenant_id: str,
        roles: frozenset[str],
        mode: str,
        k: int,
        query: str,
        hits: list[RetrievalHit],
    ) -> None:
        async def _set() -> None:
            version = await self.get_version(tenant_id)
            key = self.build_key(tenant_id, version, roles, mode, k, query)
            await self._redis.set(key, _HITS.dump_json(hits).decode("utf-8"), ex=self._ttl())

        await self._guard("set", _set)

    async def get_stats(self, tenant_id: str, roles: frozenset[str], metric: str) -> Any | None:
        async def _get() -> Any | None:
            version = await self.get_version(tenant_id)
            raw = await self._redis.get(self.build_stats_key(tenant_id, version, roles, metric))
            return json.loads(raw) if raw is not None else None

        return await self._guard("get_stats", _get)

    async def set_stats(
        self, tenant_id: str, roles: frozenset[str], metric: str, value: Any
    ) -> None:
        async def _set() -> None:
            version = await self.get_version(tenant_id)
            key = self.build_stats_key(tenant_id, version, roles, metric)
            await self._redis.set(key, json.dumps(value), ex=STATS_TTL_SECONDS)

        await self._guard("set_stats", _set)
