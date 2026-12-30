from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from evals.report import (
    SCHEMA_VERSION,
    aggregate,
    build_report,
    percentile,
    render_markdown,
    row_failures,
    write_report,
)

CREATED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _row(query_id: str, mode: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "query_id": query_id,
        "mode": mode,
        "repeat": 0,
        "category": "factual",
        "expected_tool": "hybrid_rag_retrieval",
        "predicted_tool": "hybrid_rag_retrieval",
        "refused": False,
        "should_refuse": False,
        "recall_at_5": 1.0,
        "mrr": 1.0,
        "acl_violations": 0,
        "forbidden_hits": 0,
        "citations_total": 1,
        "citations_valid": 1,
        "citation_correct": True,
        "faithfulness": 1.0,
        "answer_correct": 1.0,
        "ttft_ms": 10.0,
        "total_ms": 20.0,
        "retrieval_ms": 5.0,
        "rerank_ms": 1.0,
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "usd_cost": 0.001,
        "judge_usd_cost": 0.002,
        "error": None,
    }
    row.update(overrides)
    row["failures"] = row_failures(row)
    return row


def _report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return build_report(
        rows=rows,
        label="unit",
        created_at=CREATED,
        git_sha="abc1234",
        dataset_sha256="d" * 64,
        manifest_sha256="m" * 64,
        llm_mode="mock",
        providers={"llm": "mock-llm", "judge": "mock-judge", "embedding": "e", "rerank": "r"},
        thresholds={"k": 5},
        limit=None,
        repeat=1,
    )


def _rows() -> list[dict[str, Any]]:
    return [
        _row("Q002", "hybrid_rerank"),
        _row("Q001", "vector_only", recall_at_5=0.5, mrr=0.5),
        _row("Q001", "hybrid_rerank"),
        _row(
            "Q003",
            "vector_only",
            category="unanswerable",
            should_refuse=True,
            refused=False,
            recall_at_5=None,
            mrr=None,
            citation_correct=None,
        ),
        _row("Q002", "vector_only"),
    ]


def test_report_schema_and_required_fields() -> None:
    report = _report(_rows())
    for key in (
        "schema_version",
        "git_sha",
        "dataset_sha256",
        "manifest_sha256",
        "providers",
        "thresholds",
        "modes",
        "rows",
    ):
        assert key in report
    assert report["schema_version"] == SCHEMA_VERSION
    assert set(report["providers"]) == {"llm", "judge", "embedding", "rerank"}
    overall = report["modes"]["vector_only"]["overall"]
    for key in (
        "recall_at_5",
        "mrr",
        "faithfulness",
        "citation_validity",
        "citation_correctness",
        "refusal_accuracy",
        "false_refusal_rate",
        "missed_refusal_rate",
        "answer_correctness",
        "routing_accuracy",
        "latency_ms",
        "usd_cost_mean",
        "usd_cost_p95",
        "prompt_tokens_mean",
        "judge_usd_cost",
    ):
        assert key in overall
    assert set(overall["latency_ms"]) == {"ttft_ms", "total_ms", "retrieval_ms", "rerank_ms"}
    assert set(overall["latency_ms"]["total_ms"]) == {"p50", "p95", "p99"}
    assert "factual" in report["modes"]["vector_only"]["by_category"]
    json.dumps(report)  # JSON-serialisable


def test_rows_are_sorted_deterministically() -> None:
    forward = _report(_rows())
    backward = _report(list(reversed(_rows())))
    assert forward["rows"] == backward["rows"]
    keys = [(r["query_id"], r["mode"]) for r in forward["rows"]]
    assert keys == sorted(keys)


def test_aggregates_are_computed_from_rows() -> None:
    agg = aggregate([r for r in _rows() if r["mode"] == "vector_only"])
    assert agg["n"] == 3
    assert agg["recall_at_5"] == pytest.approx((0.5 + 1.0) / 2, abs=1e-4)
    assert agg["missed_refusal_rate"] == 1.0
    assert agg["false_refusal_rate"] == 0.0
    assert agg["refusal_accuracy"] == pytest.approx(2 / 3, abs=1e-4)
    assert agg["citation_validity"] == 1.0
    assert agg["judge_usd_cost"] == pytest.approx(0.006)
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.0
    assert percentile([], 95) is None


def test_failures_listed() -> None:
    assert row_failures(_row("Q9", "m", recall_at_5=0.5)) == ["retrieval_miss"]
    failing = _row("Q9", "m", should_refuse=True, refused=False, citation_correct=None)
    assert "missed_refusal" in failing["failures"]


def test_markdown_has_all_tables() -> None:
    md = render_markdown(_report(_rows()))
    assert "## (a) Before/after" in md and "Δ abs" in md and "Δ rel" in md
    assert "## (b) Per-category" in md and "unanswerable" in md
    assert "## (c) Latency and cost" in md and "USD/query P95" in md
    assert "## (d) Failing queries" in md and "Q003" in md and "missed_refusal" in md


def test_markdown_without_both_modes_degrades() -> None:
    md = render_markdown(_report([_row("Q001", "hybrid_rerank")]))
    assert "are required for this table" in md
    assert "None." in md


def test_write_report_names_and_content(tmp_path: Path) -> None:
    report = _report(_rows())
    json_path, md_path = write_report(report, tmp_path / "out", CREATED)
    assert json_path.name == "20260102-030405_abc1234_unit.json"
    assert md_path.name == "20260102-030405_abc1234_unit.md"
    assert json.loads(json_path.read_text(encoding="utf-8")) == report
    assert md_path.read_text(encoding="utf-8").startswith("# Tier-2 benchmark: unit")
