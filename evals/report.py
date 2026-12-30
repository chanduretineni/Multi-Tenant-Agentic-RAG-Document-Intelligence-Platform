"""Tier-2 report building: per-mode / per-category aggregates, JSON + Markdown writers."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from evals.schema import GoldenEntry

SCHEMA_VERSION = 1
CATEGORIES = ("factual", "exact_id", "multi_hop", "unanswerable", "acl_blocked")
BASELINE_MODE = "vector_only"
CANDIDATE_MODE = "hybrid_rerank"
LATENCY_FIELDS = ("ttft_ms", "total_ms", "retrieval_ms", "rerank_ms")
FAITHFULNESS_FAIL_BELOW = 0.8

# (key, label) of the metrics shown in the before/after table.
COMPARISON_METRICS = (
    ("recall_at_5", "Recall@5"),
    ("mrr", "MRR"),
    ("faithfulness", "Faithfulness"),
    ("citation_validity", "Citation validity"),
    ("citation_correctness", "Citation correctness"),
    ("refusal_accuracy", "Refusal accuracy"),
    ("false_refusal_rate", "False-refusal rate"),
    ("missed_refusal_rate", "Missed-refusal rate"),
    ("answer_correctness", "Answer correctness"),
    ("routing_accuracy", "Routing accuracy"),
)


def should_refuse(entry: GoldenEntry) -> bool:
    return entry.category in ("unanswerable", "acl_blocked") or entry.expected_tool == "none"


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (``p`` in 0..100); ``None`` for an empty sample."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _ratio(num: int, den: int) -> float | None:
    return _round(num / den) if den else None


def _present(rows: Sequence[Mapping[str, Any]], key: str) -> list[float]:
    return [float(r[key]) for r in rows if r.get(key) is not None]


def row_failures(row: Mapping[str, Any]) -> list[str]:
    """Reasons *row* counts as a failing query (empty list = passing)."""
    reasons: list[str] = []
    if row.get("error"):
        reasons.append("error")
    if row["should_refuse"] and not row["refused"]:
        reasons.append("missed_refusal")
    if not row["should_refuse"] and row["refused"]:
        reasons.append("false_refusal")
    if row["predicted_tool"] != row["expected_tool"]:
        reasons.append("misrouted")
    if row.get("recall_at_5") is not None and row["recall_at_5"] < 1.0:
        reasons.append("retrieval_miss")
    if row.get("citation_correct") is False:
        reasons.append("citation_incorrect")
    if row["citations_valid"] < row["citations_total"]:
        reasons.append("invalid_citation")
    if row.get("faithfulness") is not None and row["faithfulness"] < FAITHFULNESS_FAIL_BELOW:
        reasons.append("unfaithful")
    if row.get("answer_correct") is not None and row["answer_correct"] < 1.0:
        reasons.append("incorrect_answer")
    if row["acl_violations"] > 0 or row["forbidden_hits"] > 0:
        reasons.append("acl_violation")
    return reasons


def aggregate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate metrics over *rows* (all rows of one mode, or of one mode+category)."""
    cited = sum(r["citations_total"] for r in rows)
    valid = sum(r["citations_valid"] for r in rows)
    answerable = [r for r in rows if r.get("citation_correct") is not None]
    refusable = [r for r in rows if r["should_refuse"]]
    answerable_all = [r for r in rows if not r["should_refuse"]]
    return {
        "n": len(rows),
        "recall_at_5": _round(_mean(_present(rows, "recall_at_5"))),
        "mrr": _round(_mean(_present(rows, "mrr"))),
        "faithfulness": _round(_mean(_present(rows, "faithfulness"))),
        "citation_validity": _ratio(valid, cited),
        "citation_correctness": _ratio(
            sum(1 for r in answerable if r["citation_correct"]), len(answerable)
        ),
        "refusal_accuracy": _ratio(
            sum(1 for r in rows if r["refused"] == r["should_refuse"]), len(rows)
        ),
        "false_refusal_rate": _ratio(
            sum(1 for r in answerable_all if r["refused"]), len(answerable_all)
        ),
        "missed_refusal_rate": _ratio(
            sum(1 for r in refusable if not r["refused"]), len(refusable)
        ),
        "answer_correctness": _round(_mean(_present(rows, "answer_correct"))),
        "routing_accuracy": _ratio(
            sum(1 for r in rows if r["predicted_tool"] == r["expected_tool"]), len(rows)
        ),
        "latency_ms": {
            field: {
                f"p{p}": _round(percentile(_present(rows, field), float(p)), 3)
                for p in (50, 95, 99)
            }
            for field in LATENCY_FIELDS
        },
        "usd_cost_mean": _round(_mean(_present(rows, "usd_cost")), 8),
        "usd_cost_p95": _round(percentile(_present(rows, "usd_cost"), 95.0), 8),
        "prompt_tokens_mean": _round(_mean(_present(rows, "prompt_tokens")), 2),
        "completion_tokens_mean": _round(_mean(_present(rows, "completion_tokens")), 2),
        "judge_usd_cost": _round(sum(_present(rows, "judge_usd_cost")), 8),
    }


def aggregate_modes(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{mode: {"overall": ..., "by_category": {category: ...}}}`` in first-seen mode order."""
    modes: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        modes.setdefault(row["mode"], []).append(row)
    return {
        mode: {
            "overall": aggregate(mode_rows),
            "by_category": {
                cat: aggregate([r for r in mode_rows if r["category"] == cat])
                for cat in CATEGORIES
                if any(r["category"] == cat for r in mode_rows)
            },
        }
        for mode, mode_rows in modes.items()
    }


def build_report(
    *,
    rows: Sequence[Mapping[str, Any]],
    label: str,
    created_at: datetime,
    git_sha: str,
    dataset_sha256: str,
    manifest_sha256: str,
    llm_mode: str,
    providers: Mapping[str, str],
    thresholds: Mapping[str, Any],
    limit: int | None,
    repeat: int,
) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda r: (r["query_id"], r["mode"], r["repeat"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "created_at": created_at.isoformat(timespec="seconds"),
        "git_sha": git_sha,
        "dataset_sha256": dataset_sha256,
        "manifest_sha256": manifest_sha256,
        "llm_mode": llm_mode,
        "limit": limit,
        "repeat": repeat,
        "providers": dict(providers),
        "thresholds": dict(thresholds),
        "modes": aggregate_modes(ordered),
        "rows": [dict(r) for r in ordered],
    }


def _fmt(value: float | None, digits: int = 4) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _abs(base: float | None, new: float | None) -> str:
    return "n/a" if base is None or new is None else f"{new - base:+.4f}"


def _rel(base: float | None, new: float | None) -> str:
    if base is None or new is None or base == 0:
        return "n/a"
    return f"{(new - base) / base * 100:+.1f}%"


def _table(header: Sequence[str], body: Sequence[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines.extend("| " + " | ".join(r) + " |" for r in body)
    return lines


def _before_after(modes: Mapping[str, Any]) -> list[str]:
    if BASELINE_MODE not in modes or CANDIDATE_MODE not in modes:
        return [f"_Both `{BASELINE_MODE}` and `{CANDIDATE_MODE}` are required for this table._"]
    base, new = modes[BASELINE_MODE]["overall"], modes[CANDIDATE_MODE]["overall"]
    body = [
        [
            label,
            _fmt(base[key]),
            _fmt(new[key]),
            _abs(base[key], new[key]),
            _rel(base[key], new[key]),
        ]
        for key, label in COMPARISON_METRICS
    ]
    return _table(["Metric", BASELINE_MODE, CANDIDATE_MODE, "Δ abs", "Δ rel"], body)


def _per_category(modes: Mapping[str, Any]) -> list[str]:
    body = [
        [
            mode,
            cat,
            str(agg["n"]),
            _fmt(agg["recall_at_5"]),
            _fmt(agg["mrr"]),
            _fmt(agg["faithfulness"]),
            _fmt(agg["citation_correctness"]),
            _fmt(agg["refusal_accuracy"]),
            _fmt(agg["answer_correctness"]),
        ]
        for mode, data in modes.items()
        for cat, agg in data["by_category"].items()
    ]
    header = ["Mode", "Category", "n", "Recall@5", "MRR", "Faithfulness"]
    header += ["Cit. correct", "Refusal acc", "Ans. correct"]
    return _table(header, body)


def _latency_cost(modes: Mapping[str, Any]) -> list[str]:
    latency = []
    for mode, data in modes.items():
        for field in LATENCY_FIELDS:
            pct = data["overall"]["latency_ms"][field]
            latency.append(
                [mode, field, _fmt(pct["p50"], 1), _fmt(pct["p95"], 1), _fmt(pct["p99"], 1)]
            )
    cost = []
    for mode, data in modes.items():
        o = data["overall"]
        cost.append(
            [
                mode,
                _fmt(o["usd_cost_mean"], 6),
                _fmt(o["usd_cost_p95"], 6),
                _fmt(o["prompt_tokens_mean"], 1),
                _fmt(o["completion_tokens_mean"], 1),
                _fmt(o["judge_usd_cost"], 6),
            ]
        )
    cost_header = ["Mode", "USD/query mean", "USD/query P95", "Prompt tok mean"]
    cost_header += ["Completion tok mean", "Judge USD (total)"]
    return [
        *_table(["Mode", "Latency (ms)", "P50", "P95", "P99"], latency),
        "",
        *_table(cost_header, cost),
    ]


def render_markdown(report: Mapping[str, Any]) -> str:
    modes: Mapping[str, Any] = report["modes"]
    providers = ", ".join(f"{k}=`{v}`" for k, v in report["providers"].items())
    failing = [
        [r["query_id"], r["mode"], r["category"], ", ".join(r["failures"])]
        for r in report["rows"]
        if r["failures"]
    ]
    lines = [
        f"# Tier-2 benchmark: {report['label']}",
        "",
        f"- git SHA: `{report['git_sha']}` | created: {report['created_at']} "
        f"| LLM mode: {report['llm_mode']}",
        f"- dataset sha256: `{report['dataset_sha256']}`",
        f"- manifest sha256: `{report['manifest_sha256']}`",
        f"- providers: {providers}",
        f"- rows: {len(report['rows'])} (limit={report['limit']}, repeat={report['repeat']})",
        "",
        f"## (a) Before/after: `{BASELINE_MODE}` vs `{CANDIDATE_MODE}`",
        "",
        *_before_after(modes),
        "",
        "## (b) Per-category",
        "",
        *_per_category(modes),
        "",
        "## (c) Latency and cost",
        "",
        *_latency_cost(modes),
        "",
        "## (d) Failing queries",
        "",
        *(_table(["Query", "Mode", "Category", "Reasons"], failing) if failing else ["None."]),
        "",
    ]
    return "\n".join(lines)


def _safe_label(label: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", label).strip("-") or "run"


def write_report(
    report: Mapping[str, Any], output_dir: Path, created_at: datetime
) -> tuple[Path, Path]:
    """Write ``{YYYYMMDD-HHMMSS}_{git_sha}_{label}.json`` and the matching ``.md``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{created_at:%Y%m%d-%H%M%S}_{report['git_sha']}_{_safe_label(str(report['label']))}"
    json_path, md_path = output_dir / f"{stem}.json", output_dir / f"{stem}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path
