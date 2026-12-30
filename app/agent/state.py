"""Checkpointed graph state: JSON-native values only, and never ``roles`` (read live from auth)."""

from __future__ import annotations

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    tenant_id: str
    sub: str
    thread_id: str
    request_id: str
    question: str
    intent: str
    route_source: str  # "rules" | "llm"
    sub_queries: list[str]
    metric: str | None
    stats_result: dict[str, Any]
    retrieved: list[dict[str, Any]]  # RetrievalHit.model_dump(mode="json")
    top_score: float | None
    ticket_id: str
    ticket_ref: str
    ticket_draft: dict[str, Any]
    ticket_status: str
    approval: dict[str, Any]
    answer: dict[str, Any]  # {answer, citations, refused, refusal_reason}
    answer_changed: bool
