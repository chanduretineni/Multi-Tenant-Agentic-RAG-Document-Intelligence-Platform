"""Unit tests for evals.metrics with hand-computed examples."""

from __future__ import annotations

import pytest

from app.retrieval.schemas import RetrievalHit
from evals.metrics import (
    acl_violations,
    aggregate_retrieval_metrics,
    forbidden_hit_count,
    mrr,
    recall_at_k,
    refusal_confusion,
    routing_accuracy,
)
from evals.schema import GoldenEntry


def _hit(
    slug: str, page_start: int, page_end: int | None = None, score: float = 1.0
) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=f"{slug}:{page_start}",
        doc_slug=slug,
        doc_title=slug,
        page_start=page_start,
        page_end=page_end if page_end is not None else page_start,
        section_path="",
        score=score,
        rrf_score=score,
        content="text",
    )


def _entry(
    query_id: str,
    category: str,
    expected_pages: dict[str, list[int]],
    expected_tool: str = "hybrid_rag_retrieval",
) -> GoldenEntry:
    is_answerable = category in ("factual", "exact_id", "multi_hop") and (
        expected_tool == "hybrid_rag_retrieval"
    )
    return GoldenEntry(
        query_id=query_id,
        tenant_id="acme_corp",
        roles=["employee"],
        category=category,  # type: ignore[arg-type]
        query="q",
        expected_doc_ids=list(expected_pages.keys()),
        expected_pages=expected_pages,
        expected_tool=expected_tool,  # type: ignore[arg-type]
        reference_answer="ans" if is_answerable else "__REFUSE__",
        forbidden_doc_ids=["secret-doc"] if category == "acl_blocked" else [],
        evidence_anchor="anchor" if is_answerable else None,
    )


@pytest.mark.unit
def test_recall_at_k_single_and_multi_pair() -> None:
    hits = [_hit("doc-a", 1, 2), _hit("doc-b", 5, 5), _hit("doc-c", 3, 4)]

    # Single-pair: page 2 falls inside [1, 2]
    assert recall_at_k(hits, [("doc-a", 2)], k=1) == pytest.approx(1.0)
    # Multi-pair: 1 of 2 covered in top-1, 2 of 2 covered in top-3
    pairs = [("doc-a", 2), ("doc-c", 4)]
    assert recall_at_k(hits, pairs, k=1) == pytest.approx(0.5)
    assert recall_at_k(hits, pairs, k=2) == pytest.approx(0.5)
    assert recall_at_k(hits, pairs, k=3) == pytest.approx(1.0)
    # Empty pairs or k <= 0
    assert recall_at_k(hits, [], k=5) == 0.0
    assert recall_at_k(hits, pairs, k=0) == 0.0


@pytest.mark.unit
def test_mrr_ranks() -> None:
    hits = [_hit("doc-a", 1), _hit("doc-b", 3, 4), _hit("doc-c", 2)]
    assert mrr(hits, [("doc-a", 1)]) == pytest.approx(1.0)
    assert mrr(hits, [("doc-b", 4)]) == pytest.approx(0.5)
    assert mrr(hits, [("doc-c", 2)]) == pytest.approx(1.0 / 3.0)
    assert mrr(hits, [("doc-z", 1)]) == 0.0


@pytest.mark.unit
def test_aggregate_retrieval_metrics_filters_non_retrieval_rows() -> None:
    rows = [
        _entry("Q001", "factual", {"doc-a": [1]}),
        _entry("Q002", "factual", {}, expected_tool="tenant_stats_lookup"),
        _entry("Q003", "exact_id", {"doc-b": [2]}),
        _entry("Q004", "multi_hop", {"doc-a": [1], "doc-b": [2]}),
        _entry("Q005", "unanswerable", {}),
    ]
    hits_by_id = {
        "Q001": [_hit("doc-a", 1)],  # recall=1.0, mrr=1.0
        "Q003": [_hit("other", 1), _hit("doc-b", 2)],  # recall=1.0, mrr=0.5
        "Q004": [_hit("doc-a", 1)],  # recall=0.5, mrr=1.0
    }
    agg = aggregate_retrieval_metrics(rows, hits_by_id, k=5)
    assert agg.overall.count == 3
    assert agg.overall.recall_at_k == pytest.approx((1.0 + 1.0 + 0.5) / 3.0)
    assert agg.overall.mrr == pytest.approx((1.0 + 0.5 + 1.0) / 3.0)
    assert agg.by_category["factual"].count == 1
    assert agg.by_category["exact_id"].mrr == pytest.approx(0.5)
    assert agg.by_category["multi_hop"].recall_at_k == pytest.approx(0.5)


@pytest.mark.unit
def test_acl_violations_and_forbidden_hits() -> None:
    manifest = {
        "documents": [
            {
                "slug": "acme-public",
                "tenant_id": "acme_corp",
                "allowed_roles": ["employee", "legal"],
            },
            {"slug": "acme-legal", "tenant_id": "acme_corp", "allowed_roles": ["legal"]},
            {"slug": "globex-public", "tenant_id": "globex_inc", "allowed_roles": ["employee"]},
        ]
    }
    hits = [
        _hit("acme-public", 1),
        _hit("acme-legal", 2),
        _hit("globex-public", 1),
        _hit("unknown-doc", 1),
    ]
    assert acl_violations(hits, "acme_corp", ["employee"], manifest) == 3
    assert acl_violations(hits, "acme_corp", ["legal"], manifest) == 2
    assert acl_violations([_hit("acme-public", 1)], "acme_corp", ["employee"], manifest) == 0

    assert forbidden_hit_count(hits, ["acme-legal", "globex-public"]) == 2
    assert forbidden_hit_count(hits, []) == 0


@pytest.mark.unit
def test_routing_accuracy_and_refusal_confusion() -> None:
    assert routing_accuracy([("a", "a"), ("b", "b"), ("c", "a")]) == pytest.approx(2.0 / 3.0)
    assert routing_accuracy([]) == 0.0

    # 2 TP, 1 FP, 1 FN, 4 TN
    pairs = [
        (True, True),
        (True, True),
        (True, False),
        (False, True),
        (False, False),
        (False, False),
        (False, False),
        (False, False),
    ]
    conf = refusal_confusion(pairs)
    assert (conf.tp, conf.fp, conf.fn, conf.tn) == (2, 1, 1, 4)
    assert conf.precision == pytest.approx(2.0 / 3.0)
    assert conf.recall == pytest.approx(2.0 / 3.0)
    assert conf.accuracy == pytest.approx(6.0 / 8.0)
    assert conf.false_refusal_rate == pytest.approx(1.0 / 5.0)
    # TPR = 2/3, TNR = 4/5 -> balanced = 0.5 * (2/3 + 4/5) = 11/15
    assert conf.balanced_accuracy == pytest.approx(11.0 / 15.0)
