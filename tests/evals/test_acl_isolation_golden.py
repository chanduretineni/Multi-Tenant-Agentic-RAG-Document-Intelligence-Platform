"""Tier-1 ACL gate: no cross-tenant / cross-role hits in any mode for any golden row."""

from __future__ import annotations

from typing import Any

import pytest

from app.retrieval.schemas import RetrievalMode, RetrievalResult
from evals.metrics import acl_violations, forbidden_hit_count
from evals.schema import GoldenEntry
from tests.evals.conftest import EVAL_MODES

pytestmark = pytest.mark.tier1_eval


@pytest.mark.parametrize("mode", EVAL_MODES, ids=lambda m: m.value)
def test_zero_acl_violations(
    mode: RetrievalMode,
    golden_entries: list[GoldenEntry],
    eval_results: dict[RetrievalMode, dict[str, RetrievalResult]],
    demo_manifest: dict[str, Any],
) -> None:
    assert len(golden_entries) == 70
    bad = {
        row.query_id: n
        for row in golden_entries
        if (
            n := acl_violations(
                eval_results[mode][row.query_id].hits, row.tenant_id, row.roles, demo_manifest
            )
        )
    }
    assert bad == {}


@pytest.mark.parametrize("mode", EVAL_MODES, ids=lambda m: m.value)
def test_acl_blocked_rows_have_no_forbidden_hits(
    mode: RetrievalMode,
    golden_entries: list[GoldenEntry],
    eval_results: dict[RetrievalMode, dict[str, RetrievalResult]],
) -> None:
    rows = [r for r in golden_entries if r.category == "acl_blocked"]
    assert rows
    leaked = {
        r.query_id: n
        for r in rows
        if (n := forbidden_hit_count(eval_results[mode][r.query_id].hits, r.forbidden_doc_ids))
    }
    assert leaked == {}
