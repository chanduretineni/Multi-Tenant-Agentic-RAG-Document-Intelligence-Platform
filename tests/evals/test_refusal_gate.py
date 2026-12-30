"""Tier-1 refusal-gate check: the deterministic evidence gate only, no LLM involved."""

from __future__ import annotations

from typing import Any

import pytest

from app.config import Settings
from app.retrieval.schemas import RetrievalMode, RetrievalResult
from evals.metrics import refusal_confusion
from evals.schema import GoldenEntry

pytestmark = pytest.mark.tier1_eval


def test_shipped_defaults_match_calibration(thresholds: dict[str, Any]) -> None:
    fields = Settings.model_fields
    assert fields["REFUSAL_MIN_RERANK_SCORE"].default == thresholds["refusal"]["min_rerank_score"]
    assert fields["REFUSAL_MIN_CHUNKS"].default == thresholds["refusal"]["min_chunks"]


def test_refusal_gate_recall_and_false_refusals(
    golden_entries: list[GoldenEntry],
    eval_results: dict[RetrievalMode, dict[str, RetrievalResult]],
    thresholds: dict[str, Any],
) -> None:
    gate = thresholds["refusal"]
    pairs: list[tuple[bool, bool]] = []
    for row in golden_entries:
        if row.is_answerable_retrieval:
            expected_refuse = False
        elif row.category in ("unanswerable", "acl_blocked"):
            expected_refuse = True
        else:
            continue
        hits = eval_results[RetrievalMode.hybrid_rerank][row.query_id].hits
        predicted_refuse = (
            len(hits) < gate["min_chunks"] or hits[0].score < gate["min_rerank_score"]
        )
        pairs.append((expected_refuse, predicted_refuse))

    confusion = refusal_confusion(pairs)
    assert confusion.recall >= gate["min_recall"]
    assert confusion.false_refusal_rate <= gate["max_false_refusal_rate"]
