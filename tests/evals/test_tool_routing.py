"""Tier-1 routing gate: ``route_query`` (rules + ``MockLLM`` fallback) over the golden set."""

from __future__ import annotations

from typing import Any

import pytest

from evals.metrics import routing_accuracy
from evals.schema import GoldenEntry

pytestmark = pytest.mark.tier1_eval


def test_routing_accuracy_meets_threshold(
    golden_entries: list[GoldenEntry],
    eval_routes: dict[str, str],
    thresholds: dict[str, Any],
) -> None:
    pairs = [(row.expected_tool, eval_routes[row.query_id]) for row in golden_entries]
    assert routing_accuracy(pairs) >= thresholds["routing"]["min_accuracy"]


@pytest.mark.parametrize("tool", ["tenant_stats_lookup", "create_compliance_ticket", "none"])
def test_deterministic_routes_are_exact(
    tool: str,
    golden_entries: list[GoldenEntry],
    eval_routes: dict[str, str],
) -> None:
    rows = [r for r in golden_entries if r.expected_tool == tool]
    assert rows
    wrong = {r.query_id: eval_routes[r.query_id] for r in rows if eval_routes[r.query_id] != tool}
    assert wrong == {}
