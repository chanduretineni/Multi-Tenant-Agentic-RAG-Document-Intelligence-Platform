from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.context import get_auth_context
from app.core.hashing import normalize_query
from app.observability.timings import get_request_timings
from app.observability.tracing import get_tracer
from app.providers.embeddings.base import Embedder
from app.providers.rerank.base import Reranker
from app.retrieval.query_text import build_or_tsquery
from app.retrieval.repository import ChunkRepository
from app.retrieval.schemas import (
    RetrievalHit,
    RetrievalMode,
    RetrievalResult,
    RetrievalTimings,
)
from app.retrieval.sql import HYBRID_SQL, VECTOR_ONLY_SQL

RepoFactory = Callable[[], AbstractAsyncContextManager[ChunkRepository]]


class RetrievalCachePort(Protocol):
    """Seam for the P2-T04 Redis cache-aside (version-keyed, per tenant + role set).

    Implementations must swallow their own errors and return ``None`` / do nothing on failure.
    """

    async def get(
        self, tenant_id: str, roles: frozenset[str], mode: str, k: int, query: str
    ) -> list[RetrievalHit] | None: ...

    async def set(
        self,
        tenant_id: str,
        roles: frozenset[str],
        mode: str,
        k: int,
        query: str,
        hits: list[RetrievalHit],
    ) -> None: ...


def repo_factory_from_sessionmaker(sm: async_sessionmaker[AsyncSession]) -> RepoFactory:
    """One short-lived session (= one transaction) per search."""

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ChunkRepository]:
        async with sm() as session:
            yield ChunkRepository(session)

    return _factory


def repo_factory_from_session(session: AsyncSession) -> RepoFactory:
    """Reuse a caller-owned session (e.g. the FastAPI request session)."""

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ChunkRepository]:
        yield ChunkRepository(session)

    return _factory


class RetrievalService:
    def __init__(
        self,
        embedder: Embedder,
        reranker: Reranker,
        repo_factory: RepoFactory,
        cache: RetrievalCachePort | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._embedder = embedder
        self._reranker = reranker
        self._repo_factory = repo_factory
        self._cache = cache
        self._settings = settings or get_settings()

    async def search(
        self,
        query: str,
        mode: RetrievalMode,
        top_k: int,
        use_cache: bool = True,
    ) -> RetrievalResult:
        started = time.perf_counter()
        ctx = get_auth_context()
        settings = self._settings
        q = normalize_query(query)

        cache = self._cache if (use_cache and settings.CACHE_ENABLED) else None
        if cache is not None:
            cached = await cache.get(ctx.tenant_id, ctx.roles, mode.value, top_k, q)
            if cached is not None:
                total_ms = (time.perf_counter() - started) * 1000.0
                self._record(RetrievalTimings(total_ms=total_ms), cache_hit=True)
                return RetrievalResult(
                    mode=mode,
                    cache_hit=True,
                    timings=RetrievalTimings(total_ms=total_ms),
                    hits=cached,
                )

        tracer = get_tracer()
        t = time.perf_counter()
        with tracer.span("embed_query", input={"mode": mode.value}) as sp:
            qvec = await self._embedder.aembed_query(q)
            embed_ms = (time.perf_counter() - t) * 1000.0
            sp.update(output={"ms": embed_ms, "cache_hit": False})

        rerank = mode is RetrievalMode.hybrid_rerank
        top_n = max(settings.RERANK_CANDIDATES, top_k) if rerank else top_k
        cand_k = max(settings.RETRIEVAL_CANDIDATE_K, top_n)
        mode_sql = VECTOR_ONLY_SQL if mode is RetrievalMode.vector_only else HYBRID_SQL

        t = time.perf_counter()
        with tracer.span("sql_search", input={"candidates": cand_k, "top_n": top_n}) as sp:
            async with self._repo_factory() as repo:
                hits = await repo.search(mode_sql, qvec, build_or_tsquery(q), cand_k, top_n)
            sql_ms = (time.perf_counter() - t) * 1000.0
            sp.update(output={"ms": sql_ms, "cache_hit": False, "n_hits": len(hits)})

        rerank_ms = 0.0
        if rerank and hits:
            t = time.perf_counter()
            with tracer.span("rerank", input={"n_candidates": len(hits)}) as sp:
                passages = [f"{h.doc_title} > {h.section_path}\n{h.content}" for h in hits]
                scores = await self._reranker.arerank(q, passages)
                rerank_ms = (time.perf_counter() - t) * 1000.0
                sp.update(output={"ms": rerank_ms, "cache_hit": False})
            ranked = sorted(zip(scores, hits, strict=True), key=lambda p: p[0], reverse=True)
            hits = [h.model_copy(update={"score": float(s)}) for s, h in ranked]
        hits = hits[:top_k]

        if cache is not None:
            await cache.set(ctx.tenant_id, ctx.roles, mode.value, top_k, q, hits)

        timings = RetrievalTimings(
            embed_ms=embed_ms,
            sql_ms=sql_ms,
            rerank_ms=rerank_ms,
            total_ms=(time.perf_counter() - started) * 1000.0,
        )
        self._record(timings, cache_hit=False)
        return RetrievalResult(mode=mode, cache_hit=False, timings=timings, hits=hits)

    @staticmethod
    def _record(timings: RetrievalTimings, *, cache_hit: bool) -> None:
        request_timings = get_request_timings()
        if request_timings is None:
            return
        request_timings.add_ms("embed_ms", timings.embed_ms)
        request_timings.add_ms("sql_ms", timings.sql_ms)
        request_timings.add_ms("retrieval_ms", timings.embed_ms + timings.sql_ms)
        request_timings.add_ms("rerank_ms", timings.rerank_ms)
        request_timings.cache_hit = request_timings.cache_hit or cache_hit
