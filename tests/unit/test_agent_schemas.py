from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agent.schemas import AnswerResult, Citation, RouteDecision, StatsMetric, TicketDraft

pytestmark = pytest.mark.unit


def test_stats_metric_members() -> None:
    assert {m.value for m in StatsMetric} == {
        "document_count",
        "chunk_count",
        "documents_by_type",
        "recent_documents",
        "ingestion_job_status_counts",
    }


def test_route_decision_metric_optional_and_validated() -> None:
    assert RouteDecision(intent="document_qa", reason="r").metric is None
    decision = RouteDecision(intent="metadata", metric=StatsMetric.chunk_count, reason="r")
    assert decision.metric is StatsMetric.chunk_count
    assert RouteDecision.model_validate({"intent": "x", "metric": "chunk_count", "reason": "r"})
    with pytest.raises(ValidationError):
        RouteDecision.model_validate({"intent": "x", "metric": "DROP TABLE", "reason": "r"})


def test_answer_result_requires_citation_when_not_refused() -> None:
    ok = AnswerResult(
        answer="Rotate every 90 days [a:1]",
        citations=[Citation(doc="a", page=1)],
        refused=False,
    )
    assert ok.refusal_reason is None
    with pytest.raises(ValidationError):
        AnswerResult(answer="x", citations=[], refused=False)


def test_answer_result_requires_reason_when_refused() -> None:
    ok = AnswerResult(answer="n/a", citations=[], refused=True, refusal_reason="insufficient")
    assert ok.refused
    for reason in (None, "", "   "):
        with pytest.raises(ValidationError):
            AnswerResult(answer="n/a", citations=[], refused=True, refusal_reason=reason)


def test_ticket_draft_unchanged_constraints() -> None:
    base = {"title": "t", "description": "d", "severity": "low"}
    assert TicketDraft(**base).related_doc_slugs == []  # type: ignore[arg-type]
    for bad in (
        {**base, "title": "x" * 121},
        {**base, "description": "x" * 2001},
        {**base, "severity": "urgent"},
        {**base, "related_doc_slugs": ["a"] * 6},
        {**base, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            TicketDraft.model_validate(bad)
