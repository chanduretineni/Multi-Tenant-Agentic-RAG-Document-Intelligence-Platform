from __future__ import annotations

import pytest
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agent.tools.rag_tool import hybrid_rag_retrieval
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import ValidationFailed
from app.retrieval.schemas import RetrievalHit, RetrievalMode, RetrievalResult, RetrievalTimings
from app.retrieval.service import RetrievalService
from tests.integration.retrieval_helpers import insert_doc, make_service, text_vec

pytestmark = pytest.mark.integration

TENANT = "rag_tool_tenant"
BASE = get_settings()


def _hit(chunk_id: str, score: float) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=chunk_id,
        doc_slug=f"doc-{chunk_id}",
        doc_title="t",
        page_start=1,
        page_end=1,
        section_path="",
        score=score,
        rrf_score=0.01,
        content="c",
    )


class FakeService:
    """Stands in for RetrievalService: returns canned hits per query and records calls."""

    def __init__(self, by_query: dict[str, list[RetrievalHit]]) -> None:
        self.by_query = by_query
        self.calls: list[tuple[str, RetrievalMode, int]] = []

    async def search(
        self, query: str, mode: RetrievalMode, top_k: int, use_cache: bool = True
    ) -> RetrievalResult:
        self.calls.append((query, mode, top_k))
        return RetrievalResult(
            mode=mode,
            timings=RetrievalTimings(embed_ms=1.0, sql_ms=2.0, rerank_ms=3.0, total_ms=6.0),
            hits=self.by_query.get(query, []),
        )


def _svc(fake: FakeService) -> RetrievalService:
    return fake  # type: ignore[return-value]


async def test_dedupe_keeps_highest_score_sorted_and_aggregates_timings() -> None:
    fake = FakeService(
        {
            "a": [_hit("c1", 0.2), _hit("c2", 0.9)],
            "b": [_hit("c1", 0.7), _hit("c3", 0.5)],
        }
    )
    result = await hybrid_rag_retrieval(_svc(fake), ["a", "b"], BASE)
    assert [(h.chunk_id, h.score) for h in result.hits] == [("c2", 0.9), ("c1", 0.7), ("c3", 0.5)]
    assert result.top_score == 0.9
    assert result.timings.embed_ms == 2.0
    assert result.timings.sql_ms == 4.0
    assert result.timings.rerank_ms == 6.0
    assert all(k == BASE.FINAL_TOP_K for _, _, k in fake.calls)
    assert {m for _, m, _ in fake.calls} == {RetrievalMode.hybrid_rerank}


async def test_negative_top_score_is_preserved_and_empty_is_none() -> None:
    fake = FakeService({"a": [_hit("c1", -3.5), _hit("c2", -7.25)]})
    result = await hybrid_rag_retrieval(_svc(fake), ["a"], BASE)
    assert result.top_score == -3.5
    empty = await hybrid_rag_retrieval(_svc(fake), ["nothing"], BASE)
    assert empty.hits == [] and empty.top_score is None


async def test_subquery_cap_and_empty_rejected() -> None:
    queries = [f"q{i}" for i in range(BASE.MAX_SUBQUERIES + 3)]
    fake = FakeService({})
    result = await hybrid_rag_retrieval(_svc(fake), queries, BASE)
    assert result.queries == queries[: BASE.MAX_SUBQUERIES]
    assert [q for q, _, _ in fake.calls] == queries[: BASE.MAX_SUBQUERIES]

    for bad in ([], ["", "   "]):
        with pytest.raises(ValidationFailed):
            await hybrid_rag_retrieval(_svc(FakeService({})), bad, BASE)


async def test_unsupported_agent_mode_rejected() -> None:
    settings = BASE.model_copy(update={"AGENT_RETRIEVAL_MODE": "fts_only"})
    with pytest.raises(ValidationFailed):
        await hybrid_rag_retrieval(_svc(FakeService({})), ["a"], settings)


async def test_real_service_scopes_by_auth_context(
    sync_engine: Engine, async_engine: AsyncEngine
) -> None:
    allowed = "passwords must be rotated every ninety days"
    legal_text = "legal hold procedure for contract disputes"
    insert_doc(
        sync_engine,
        tenant=TENANT,
        slug="handbook",
        roles=["employee"],
        chunks=[(allowed, text_vec(allowed))],
    )
    insert_doc(
        sync_engine,
        tenant=TENANT,
        slug="legal",
        roles=["legal"],
        chunks=[(legal_text, text_vec(legal_text))],
    )
    set_auth_context(AuthContext(sub="u", tenant_id=TENANT, roles=frozenset({"employee"})))
    try:
        result = await hybrid_rag_retrieval(make_service(async_engine), [allowed, legal_text], BASE)
    finally:
        auth_ctx.set(None)
    assert {h.doc_slug for h in result.hits} == {"handbook"}
    assert result.top_score is not None
