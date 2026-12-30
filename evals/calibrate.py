"""Calibrate Tier-1 retrieval, routing, and refusal thresholds against the demo corpus.

Run: ``python -m evals.calibrate``
"""

from __future__ import annotations

import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any

from app.agent.nodes.route_query import make_route_query
from app.agent.state import AgentState
from app.providers.llm.mock import MockLLM
from app.retrieval.schemas import RetrievalHit, RetrievalMode, RetrievalResult
from evals.corpus_harness import DemoCorpusHarness, create_demo_corpus_harness, load_golden_entries
from evals.metrics import (
    RefusalConfusion,
    RetrievalMetrics,
    aggregate_retrieval_metrics,
    expected_pairs_for,
    recall_at_k,
    refusal_confusion,
    routing_accuracy,
)
from evals.schema import GoldenEntry
from evals.validate_golden import REPO_ROOT

DEFAULT_THRESHOLDS_PATH = REPO_ROOT / "evals" / "thresholds.json"

INTENT_TO_TOOL = {
    "document_qa": "hybrid_rag_retrieval",
    "metadata_lookup": "tenant_stats_lookup",
    "actionable_workflow": "create_compliance_ticket",
    "out_of_scope": "none",
}


def floor_to_0_01(value: float) -> float:
    return math.floor(value * 100.0 + 1e-9) / 100.0


def ceil_to_0_01(value: float) -> float:
    return math.ceil(value * 100.0 - 1e-9) / 100.0


def _refusal_pairs(
    entries: list[GoldenEntry],
    rerank_results: dict[str, RetrievalResult],
    threshold: float,
    min_chunks: int = 1,
) -> list[tuple[bool, bool]]:
    pairs: list[tuple[bool, bool]] = []
    for row in entries:
        if row.is_answerable_retrieval:
            expected_refuse = False
        elif row.category in ("unanswerable", "acl_blocked"):
            expected_refuse = True
        else:
            continue
        hits = rerank_results[row.query_id].hits
        top = hits[0].score if hits else None
        predicted_refuse = len(hits) < min_chunks or top is None or top < threshold
        pairs.append((expected_refuse, predicted_refuse))
    return pairs


def sweep_refusal_threshold(
    entries: list[GoldenEntry],
    rerank_results: dict[str, RetrievalResult],
    min_chunks: int = 1,
) -> tuple[float, RefusalConfusion]:
    """Sweep ``REFUSAL_MIN_RERANK_SCORE`` to maximize balanced accuracy."""
    scores = sorted(
        {
            rerank_results[r.query_id].hits[0].score
            for r in entries
            if (r.is_answerable_retrieval or r.category in ("unanswerable", "acl_blocked"))
            and rerank_results[r.query_id].hits
        }
    )
    if not scores:
        conf = refusal_confusion(_refusal_pairs(entries, rerank_results, 0.0, min_chunks))
        return 0.0, conf

    candidates = [scores[0] - 0.5]
    candidates.extend(0.5 * (a + b) for a, b in zip(scores, scores[1:], strict=True))
    candidates.append(scores[-1] + 0.5)

    scored: list[tuple[float, RefusalConfusion]] = [
        (cand, refusal_confusion(_refusal_pairs(entries, rerank_results, cand, min_chunks)))
        for cand in candidates
    ]
    best_ba = max(conf.balanced_accuracy for _, conf in scored)
    best_frr = min(
        conf.false_refusal_rate
        for _, conf in scored
        if math.isclose(conf.balanced_accuracy, best_ba)
    )
    tied = [
        cand
        for cand, conf in scored
        if math.isclose(conf.balanced_accuracy, best_ba)
        and math.isclose(conf.false_refusal_rate, best_frr)
    ]
    raw_best = round(tied[len(tied) // 2], 2)
    rounded_conf = refusal_confusion(_refusal_pairs(entries, rerank_results, raw_best, min_chunks))
    if rounded_conf.balanced_accuracy + 1e-9 >= best_ba:
        return raw_best, rounded_conf
    exact_best = round(tied[len(tied) // 2], 4)
    return exact_best, refusal_confusion(
        _refusal_pairs(entries, rerank_results, exact_best, min_chunks)
    )


async def _evaluate_routing(entries: list[GoldenEntry], harness: DemoCorpusHarness) -> float:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.agent.graph import AgentDeps
    from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker

    engine = create_async_engine(harness.async_url, poolclass=NullPool)
    try:
        sm = async_sessionmaker(engine, expire_on_commit=False)
        deps = AgentDeps(
            llm=MockLLM(ttft_ms=0, token_delay_ms=0),
            retrieval=RetrievalService(
                embedder=harness.embedder,
                reranker=harness.reranker,
                repo_factory=repo_factory_from_sessionmaker(sm),
                cache=None,
                settings=harness.settings,
            ),
            session_factory=sm,
            settings=harness.settings,
        )
        route_node = make_route_query(deps)
        pairs: list[tuple[str, str]] = []
        for row in entries:
            state: AgentState = {"question": row.query}
            out = await route_node(state)
            predicted_tool = INTENT_TO_TOOL[out["intent"]]
            pairs.append((row.expected_tool, predicted_tool))
        return routing_accuracy(pairs)
    finally:
        await engine.dispose()


def _print_metrics(metrics_by_mode: dict[RetrievalMode, RetrievalMetrics]) -> None:
    print("\n=== Tier-1 Retrieval Calibration ===")
    for mode, m in metrics_by_mode.items():
        print(
            f"{mode.value:14s} | overall R@5={m.overall.recall_at_k:.4f} MRR={m.overall.mrr:.4f} "
            f"(n={m.overall.count})"
        )
        for cat in ("factual", "exact_id", "multi_hop"):
            c = m.by_category[cat]
            print(f"  {cat:12s} | R@5={c.recall_at_k:.4f} MRR={c.mrr:.4f} (n={c.count})")


def _failing_queries(
    entries: list[GoldenEntry],
    hits_by_id: dict[str, list[RetrievalHit]],
    k: int = 5,
) -> list[str]:
    failing: list[str] = []
    for row in entries:
        if row.is_answerable_retrieval:
            r = recall_at_k(hits_by_id.get(row.query_id, []), expected_pairs_for(row), k)
            if r < 1.0:
                failing.append(f"{row.query_id} ({row.category}, R@{k}={r:.2f}): {row.query}")
    return failing


async def run_calibration(output_path: Path = DEFAULT_THRESHOLDS_PATH) -> int:
    entries = load_golden_entries()
    modes = (
        RetrievalMode.vector_only,
        RetrievalMode.hybrid,
        RetrievalMode.hybrid_rerank,
    )

    with create_demo_corpus_harness() as harness:
        results_by_mode: dict[RetrievalMode, dict[str, RetrievalResult]] = {}
        hits_by_mode: dict[RetrievalMode, dict[str, list[RetrievalHit]]] = {}
        for mode in modes:
            print(f"Running {mode.value} ({len(entries)} queries)...", flush=True)
            mode_res: dict[str, RetrievalResult] = {}
            mode_hits: dict[str, list[RetrievalHit]] = {}
            for row in entries:
                res = await harness.retrieve(row, mode)
                mode_res[row.query_id] = res
                mode_hits[row.query_id] = res.hits
            results_by_mode[mode] = mode_res
            hits_by_mode[mode] = mode_hits

        metrics_by_mode = {
            mode: aggregate_retrieval_metrics(entries, hits_by_mode[mode], k=5) for mode in modes
        }
        _print_metrics(metrics_by_mode)

        vec_m = metrics_by_mode[RetrievalMode.vector_only]
        rerank_m = metrics_by_mode[RetrievalMode.hybrid_rerank]
        overall_delta = (
            rerank_m.overall.recall_at_5
            if False
            else (rerank_m.overall.recall_at_k - vec_m.overall.recall_at_k)
        )
        exact_delta = (
            rerank_m.by_category["exact_id"].recall_at_k - vec_m.by_category["exact_id"].recall_at_k
        )

        if overall_delta <= 0.0 or exact_delta <= 0.0:
            print(
                "\nFAIL: Benchmark design acceptance check failed! "
                "hybrid_rerank Recall@5 must be strictly greater than vector_only "
                f"both overall (delta={overall_delta:+.4f}) "
                f"and on exact_id (delta={exact_delta:+.4f})."
            )
            print("Failing queries under hybrid_rerank:")
            for line in _failing_queries(entries, hits_by_mode[RetrievalMode.hybrid_rerank]):
                print(f"  - {line}")
            await harness.aclose_loop_engines()
            return 1

        refusal_thresh, refusal_conf = sweep_refusal_threshold(
            entries, results_by_mode[RetrievalMode.hybrid_rerank], min_chunks=1
        )
        routing_acc = await _evaluate_routing(entries, harness)

        print(
            f"\nRefusal gate sweep: threshold={refusal_thresh} "
            f"balanced_acc={refusal_conf.balanced_accuracy:.4f} "
            f"recall={refusal_conf.recall:.4f} frr={refusal_conf.false_refusal_rate:.4f}"
        )
        print(f"Routing accuracy: {routing_acc:.4f}")

        thresholds: dict[str, Any] = {
            "embedding_model": harness.settings.EMBEDDING_MODEL,
            "reranker_model": harness.settings.RERANKER_MODEL,
            "k": 5,
            "measured": {
                mode.value: {
                    "overall": {
                        "recall_at_5": round(m.overall.recall_at_k, 4),
                        "mrr": round(m.overall.mrr, 4),
                    },
                    "by_category": {
                        cat: {
                            "recall_at_5": round(c.recall_at_k, 4),
                            "mrr": round(c.mrr, 4),
                        }
                        for cat, c in m.by_category.items()
                    },
                }
                for mode, m in metrics_by_mode.items()
            },
            "hybrid_rerank": {
                "recall_at_5": floor_to_0_01(rerank_m.overall.recall_at_k - 0.03),
                "mrr": floor_to_0_01(rerank_m.overall.mrr - 0.03),
            },
            "min_delta_recall_at_5": max(0.01, floor_to_0_01(overall_delta - 0.02)),
            "exact_id": {
                "hybrid_rerank_recall_at_5": floor_to_0_01(
                    rerank_m.by_category["exact_id"].recall_at_k - 0.03
                ),
                "min_delta_recall_at_5": max(0.01, floor_to_0_01(exact_delta - 0.02)),
            },
            "routing": {
                "min_accuracy": floor_to_0_01(routing_acc - 0.03),
            },
            "refusal": {
                "min_chunks": 1,
                "min_rerank_score": refusal_thresh,
                "min_recall": max(0.0, floor_to_0_01(refusal_conf.recall - 0.03)),
                "max_false_refusal_rate": min(
                    1.0, ceil_to_0_01(refusal_conf.false_refusal_rate + 0.03)
                ),
            },
        }
        await asyncio.to_thread(
            output_path.write_text,
            json.dumps(thresholds, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"\nWrote {output_path}")
        await harness.aclose_loop_engines()
    return 0


def main() -> int:
    return asyncio.run(run_calibration())


if __name__ == "__main__":
    sys.exit(main())
