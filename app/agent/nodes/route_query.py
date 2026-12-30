"""Rules-first routing (high precision); abstains to an LLM classifier."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from app.agent.nodes._common import NodeFn, record_usage, traced_node
from app.agent.schemas import RouteDecision, StatsMetric
from app.agent.state import AgentState

if TYPE_CHECKING:
    from app.agent.graph import AgentDeps

INTENTS = {"document_qa", "metadata_lookup", "actionable_workflow", "out_of_scope"}

_I = re.IGNORECASE
_TICKET = [
    re.compile(r"(create|open|file|raise|log).{0,40}(ticket|compliance)", _I),
    re.compile(r"flag .{0,40}policy gap", _I),
]
_METADATA: list[tuple[re.Pattern[str], StatsMetric]] = [
    (re.compile(r"how many chunks", _I), StatsMetric.chunk_count),
    (re.compile(r"how many (documents|files)", _I), StatsMetric.document_count),
    (re.compile(r"list .*documents", _I), StatsMetric.recent_documents),
    (re.compile(r"recent(ly)? (uploaded|ingested)", _I), StatsMetric.recent_documents),
    (re.compile(r"ingestion (status|jobs)", _I), StatsMetric.ingestion_job_status_counts),
]
_OUT_OF_SCOPE = [
    re.compile(
        r"^\s*(hi|hello|hey|good (morning|afternoon|evening)|thanks|thank you)\b[\s!.,?]*$", _I
    ),
    re.compile(r"\b(weather|forecast|jokes?|poems?|poetry)\b", _I),
    re.compile(r"\bwhat('s| is) \d+(\.\d+)?\s*[-+*/x×÷]\s*\d+", _I),
    re.compile(r"\b(calculate|solve)\b.*\d", _I),
]

_SYSTEM = (
    "Classify the user's request for a document-assistant. Reply with a JSON object with keys "
    '"intent", "metric" and "reason". intent is one of: document_qa (questions answered from '
    "documents), metadata_lookup (counts or lists of documents/jobs; then metric is one of "
    + ", ".join(m.value for m in StatsMetric)
    + "), actionable_workflow (create a compliance ticket), out_of_scope (anything else). "
    "metric is null unless intent is metadata_lookup."
)


def route_by_rules(question: str) -> RouteDecision | None:
    """Return a decision, or ``None`` to abstain."""
    if any(p.search(question) for p in _TICKET):
        return RouteDecision(intent="actionable_workflow", reason="ticket action phrase")
    for pattern, metric in _METADATA:
        if pattern.search(question):
            return RouteDecision(intent="metadata_lookup", metric=metric, reason="metadata phrase")
    if any(p.search(question) for p in _OUT_OF_SCOPE):
        return RouteDecision(intent="out_of_scope", reason="out-of-scope phrase")
    return None


def _normalize(decision: RouteDecision) -> RouteDecision:
    """LLM output is untrusted: unknown/incomplete routes fall back to guarded document Q&A."""
    if decision.intent not in INTENTS or (
        decision.intent == "metadata_lookup" and decision.metric is None
    ):
        return RouteDecision(intent="document_qa", reason="normalized llm route")
    return decision


def make_route_query(deps: AgentDeps) -> NodeFn:
    @traced_node("route_query")
    async def route_query(state: AgentState) -> dict[str, Any]:
        question = state["question"]
        decision = route_by_rules(question)
        source = "rules"
        if decision is None:
            source = "llm"
            decision, usage = await deps.llm.chat_json(
                [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": question}],
                RouteDecision,
                max_tokens=128,
            )
            record_usage(usage, deps.settings)
            decision = _normalize(decision)
        return {
            "intent": decision.intent,
            "metric": decision.metric.value if decision.metric else None,
            "route_source": source,
        }

    return route_query
