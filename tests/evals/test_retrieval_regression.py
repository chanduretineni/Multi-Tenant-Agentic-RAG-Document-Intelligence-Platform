"""Tier-1 retrieval regression gate: Recall@5 / MRR per mode against calibrated thresholds."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.retrieval.schemas import RetrievalMode, RetrievalResult
from evals.metrics import RetrievalMetrics, aggregate_retrieval_metrics
from evals.schema import GoldenEntry
from evals.validate_golden import REPO_ROOT
from tests.evals.conftest import EVAL_MODES

pytestmark = pytest.mark.tier1_eval

REPORT_DIR = REPO_ROOT / "evals" / "reports"


def _metrics_by_mode(
    entries: list[GoldenEntry],
    results: dict[RetrievalMode, dict[str, RetrievalResult]],
) -> dict[RetrievalMode, RetrievalMetrics]:
    return {
        mode: aggregate_retrieval_metrics(
            entries, {qid: res.hits for qid, res in results[mode].items()}, k=5
        )
        for mode in EVAL_MODES
    }


def _write_reports(
    metrics: dict[RetrievalMode, RetrievalMetrics],
    thresholds: dict[str, Any],
) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "embedding_model": thresholds["embedding_model"],
        "reranker_model": thresholds["reranker_model"],
        "k": 5,
        "modes": {
            mode.value: {
                "overall": {"recall_at_5": m.overall.recall_at_k, "mrr": m.overall.mrr},
                "by_category": {
                    cat: {"recall_at_5": c.recall_at_k, "mrr": c.mrr, "n": c.count}
                    for cat, c in m.by_category.items()
                },
            }
            for mode, m in metrics.items()
        },
        "thresholds": {
            k: thresholds[k] for k in ("hybrid_rerank", "min_delta_recall_at_5", "exact_id")
        },
    }
    (REPORT_DIR / "tier1-latest.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")

    lines = [
        "### Tier-1 retrieval eval (Recall@5 / MRR)",
        "",
        "| Mode | Overall R@5 | Overall MRR | exact_id R@5 | factual R@5 | multi_hop R@5 |",
        "|---|---|---|---|---|---|",
    ]
    for mode, m in metrics.items():
        cat = m.by_category
        lines.append(
            f"| {mode.value} | {m.overall.recall_at_k:.4f} | {m.overall.mrr:.4f} "
            f"| {cat['exact_id'].recall_at_k:.4f} | {cat['factual'].recall_at_k:.4f} "
            f"| {cat['multi_hop'].recall_at_k:.4f} |"
        )
    (REPORT_DIR / "tier1-latest.md").write_text("\n".join(lines) + "\n", "utf-8")


def test_retrieval_regression(
    golden_entries: list[GoldenEntry],
    eval_results: dict[RetrievalMode, dict[str, RetrievalResult]],
    thresholds: dict[str, Any],
) -> None:
    metrics = _metrics_by_mode(golden_entries, eval_results)
    _write_reports(metrics, thresholds)

    vec = metrics[RetrievalMode.vector_only]
    rerank = metrics[RetrievalMode.hybrid_rerank]

    assert rerank.overall.recall_at_k >= thresholds["hybrid_rerank"]["recall_at_5"]
    assert rerank.overall.mrr >= thresholds["hybrid_rerank"]["mrr"]
    assert (
        rerank.overall.recall_at_k
        >= vec.overall.recall_at_k + thresholds["min_delta_recall_at_5"] - 1e-9
    )

    rerank_exact = rerank.by_category["exact_id"].recall_at_k
    vec_exact = vec.by_category["exact_id"].recall_at_k
    assert rerank_exact >= thresholds["exact_id"]["hybrid_rerank_recall_at_5"]
    assert rerank_exact >= vec_exact + thresholds["exact_id"]["min_delta_recall_at_5"] - 1e-9
