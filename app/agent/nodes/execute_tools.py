"""Tool execution by intent. Tenant/roles are never passed: tools read ``AuthContext``."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

from app.agent.nodes._common import NodeFn, emit, record_usage, traced_node
from app.agent.schemas import StatsMetric, SubQueries, TicketDraft
from app.agent.state import AgentState
from app.agent.tools.metadata_tool import tenant_stats
from app.agent.tools.rag_tool import RagToolResult, hybrid_rag_retrieval
from app.agent.tools.ticket_tool import propose_ticket
from app.providers.errors import InvalidLLMOutput

if TYPE_CHECKING:
    from app.agent.graph import AgentDeps

_MULTI_CLAUSE = re.compile(r"\b(and|also|compare|versus|vs)\b|;|\?.*\?", re.IGNORECASE)
_MAX_SIMPLE_WORDS = 12

_DECOMPOSE_SYSTEM = (
    "Split the user's question into at most {n} independent search queries that together cover "
    'it. Reply with a JSON object {{"sub_queries": ["..."]}}.'
)
_TICKET_SYSTEM = (
    "Draft a compliance ticket for the user's request. Reply with a JSON object with keys "
    '"title" (max 120 chars), "description" (max 2000 chars), "severity" (low, medium, high or '
    'critical) and "related_doc_slugs" (max 5, only slugs listed below).\n'
    "Evidence documents: {docs}"
)


def _is_simple(question: str) -> bool:
    return len(question.split()) <= _MAX_SIMPLE_WORDS and not _MULTI_CLAUSE.search(question)


def _retrieval_update(result: RagToolResult, queries: list[str]) -> dict[str, Any]:
    emit(
        "retrieval",
        mode=result.mode.value,
        n_hits=len(result.hits),
        cache_hit=result.cache_hit,
        retrieval_ms=result.timings.embed_ms + result.timings.sql_ms,
        rerank_ms=result.timings.rerank_ms,
        top_score=result.top_score,
    )
    return {
        "sub_queries": queries,
        "retrieved": [h.model_dump(mode="json") for h in result.hits],
        "top_score": result.top_score,
    }


def make_execute_tools(deps: AgentDeps) -> NodeFn:
    settings = deps.settings

    async def _decompose(question: str) -> list[str]:
        if _is_simple(question):
            return [question]
        try:
            parsed, usage = await deps.llm.chat_json(
                [
                    {
                        "role": "system",
                        "content": _DECOMPOSE_SYSTEM.format(n=settings.MAX_SUBQUERIES),
                    },
                    {"role": "user", "content": question},
                ],
                SubQueries,
                max_tokens=256,
            )
        except InvalidLLMOutput:
            return [question]
        record_usage(usage, settings)
        queries = [q.strip() for q in parsed.sub_queries if q.strip()]
        return queries[: settings.MAX_SUBQUERIES] or [question]

    async def _document_qa(state: AgentState) -> dict[str, Any]:
        queries = await _decompose(state["question"])
        result = await hybrid_rag_retrieval(deps.retrieval, queries, settings)
        return _retrieval_update(result, queries)

    async def _metadata_lookup(state: AgentState) -> dict[str, Any]:
        async with deps.session_factory() as session:
            stats = await tenant_stats(session, StatsMetric(state["metric"]), settings, deps.cache)
        return {"stats_result": stats}

    async def _actionable_workflow(state: AgentState) -> dict[str, Any]:
        question = state["question"]
        result = await hybrid_rag_retrieval(deps.retrieval, [question], settings)
        update = _retrieval_update(result, [question])
        slugs = sorted({h.doc_slug for h in result.hits})
        draft, usage = await deps.llm.chat_json(
            [
                {
                    "role": "system",
                    "content": _TICKET_SYSTEM.format(docs=", ".join(slugs) or "none"),
                },
                {"role": "user", "content": question},
            ],
            TicketDraft,
            max_tokens=600,
        )
        record_usage(usage, settings)
        # LLM output is untrusted: keep only slugs the caller actually retrieved.
        draft = draft.model_copy(
            update={"related_doc_slugs": [s for s in draft.related_doc_slugs if s in slugs]}
        )
        async with deps.session_factory() as session:
            ticket = await propose_ticket(session, uuid.UUID(state["thread_id"]), draft, slugs)
        return {
            **update,
            "ticket_id": str(ticket.id),
            "ticket_ref": ticket.ticket_ref,
            "ticket_draft": draft.model_dump(mode="json"),
            "ticket_status": ticket.status,
        }

    handlers = {
        "document_qa": _document_qa,
        "metadata_lookup": _metadata_lookup,
        "actionable_workflow": _actionable_workflow,
    }

    @traced_node("execute_tools")
    async def execute_tools(state: AgentState) -> dict[str, Any]:
        return await handlers[state["intent"]](state)

    return execute_tools
