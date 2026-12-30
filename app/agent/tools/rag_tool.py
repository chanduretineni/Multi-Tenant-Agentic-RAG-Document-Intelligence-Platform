"""Hybrid retrieval tool. Tenant and roles are read from ``AuthContext`` inside the service."""

from __future__ import annotations

import asyncio
import time

from pydantic import BaseModel

from app.config import Settings
from app.core.errors import ValidationFailed
from app.retrieval.schemas import RetrievalHit, RetrievalMode, RetrievalTimings
from app.retrieval.service import RetrievalService

# Agent setting values that map onto an implemented retrieval mode.
_AGENT_MODES = {
    "hybrid_rerank": RetrievalMode.hybrid_rerank,
    "hybrid_no_rerank": RetrievalMode.hybrid,
    "vector_only": RetrievalMode.vector_only,
}


class RagToolResult(BaseModel):
    queries: list[str]
    mode: RetrievalMode
    hits: list[RetrievalHit]
    # ``None`` when there are no hits; never 0.0 (cross-encoder logits can be negative).
    top_score: float | None
    cache_hit: bool
    timings: RetrievalTimings


async def hybrid_rag_retrieval(
    service: RetrievalService, queries: list[str], settings: Settings
) -> RagToolResult:
    """Run each sub-query (at most ``MAX_SUBQUERIES``; extras are dropped, not an error)."""
    cleaned = [q.strip() for q in queries if q.strip()]
    if not cleaned:
        raise ValidationFailed("At least one non-empty query is required")
    cleaned = cleaned[: settings.MAX_SUBQUERIES]

    mode = _AGENT_MODES.get(settings.AGENT_RETRIEVAL_MODE)
    if mode is None:
        raise ValidationFailed(
            f"AGENT_RETRIEVAL_MODE {settings.AGENT_RETRIEVAL_MODE!r} is not supported"
        )

    started = time.perf_counter()
    results = await asyncio.gather(
        *(service.search(q, mode=mode, top_k=settings.FINAL_TOP_K) for q in cleaned)
    )

    best: dict[str, RetrievalHit] = {}
    for result in results:
        for hit in result.hits:
            current = best.get(hit.chunk_id)
            if current is None or hit.score > current.score:
                best[hit.chunk_id] = hit
    hits = sorted(best.values(), key=lambda h: h.score, reverse=True)

    return RagToolResult(
        queries=cleaned,
        mode=mode,
        hits=hits,
        top_score=hits[0].score if hits else None,
        cache_hit=all(r.cache_hit for r in results),
        timings=RetrievalTimings(
            embed_ms=sum(r.timings.embed_ms for r in results),
            sql_ms=sum(r.timings.sql_ms for r in results),
            rerank_ms=sum(r.timings.rerank_ms for r in results),
            total_ms=(time.perf_counter() - started) * 1000.0,
        ),
    )
