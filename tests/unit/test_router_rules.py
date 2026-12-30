from __future__ import annotations

import pytest

from app.agent.nodes.route_query import route_by_rules
from app.agent.schemas import StatsMetric


@pytest.mark.parametrize(
    ("question", "intent", "metric"),
    [
        (
            "Please create a compliance ticket for the missing retention policy",
            "actionable_workflow",
            None,
        ),
        ("Open a ticket about the data breach policy gap", "actionable_workflow", None),
        ("file a compliance issue for vendor onboarding", "actionable_workflow", None),
        ("Flag the policy gap in our remote work rules", "actionable_workflow", None),
        ("How many documents do we have?", "metadata_lookup", StatsMetric.document_count),
        ("how many files are uploaded", "metadata_lookup", StatsMetric.document_count),
        ("How many chunks are indexed?", "metadata_lookup", StatsMetric.chunk_count),
        ("List all the documents", "metadata_lookup", StatsMetric.recent_documents),
        ("What was recently uploaded?", "metadata_lookup", StatsMetric.recent_documents),
        ("Show ingestion status", "metadata_lookup", StatsMetric.ingestion_job_status_counts),
        ("hello", "out_of_scope", None),
        ("Thanks!", "out_of_scope", None),
        ("What's the weather in Paris?", "out_of_scope", None),
        ("Tell me a joke", "out_of_scope", None),
        ("write a poem about autumn", "out_of_scope", None),
        ("what is 12 * 7", "out_of_scope", None),
        # ticket phrasing wins over an out-of-scope keyword
        ("create a ticket about the weather policy", "actionable_workflow", None),
    ],
)
def test_rules_route(question: str, intent: str, metric: StatsMetric | None) -> None:
    decision = route_by_rules(question)
    assert decision is not None
    assert decision.intent == intent
    assert decision.metric == metric


@pytest.mark.parametrize(
    "question",
    [
        "What is the password rotation policy?",
        "hi, what does the leave policy say about carry-over?",
        "Summarize the vendor security requirements",
        "Which document covers incident response?",
        "",
    ],
)
def test_ambiguous_abstains(question: str) -> None:
    assert route_by_rules(question) is None
