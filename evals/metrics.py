"""Pure evaluation metrics for Tier-1 retrieval, ACL, routing, and refusal gates."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.retrieval.schemas import RetrievalHit
from evals.schema import GoldenEntry

RETRIEVAL_CATEGORIES = ("factual", "exact_id", "multi_hop")


@dataclass(frozen=True)
class RetrievalSummary:
    count: int
    recall_at_k: float
    mrr: float


@dataclass(frozen=True)
class RetrievalMetrics:
    k: int
    overall: RetrievalSummary
    by_category: dict[str, RetrievalSummary]


@dataclass(frozen=True)
class RefusalConfusion:
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float
    recall: float
    accuracy: float
    false_refusal_rate: float
    balanced_accuracy: float


def hit_matches(hit: RetrievalHit, slug: str, page: int) -> bool:
    """Return True if *hit* covers the expected ``(slug, page)``."""
    return hit.doc_slug == slug and hit.page_start <= page <= hit.page_end


def expected_pairs_for(entry: GoldenEntry) -> list[tuple[str, int]]:
    """Return all ``(doc_slug, page)`` pairs expected for *entry*."""
    return [(slug, page) for slug, pages in entry.expected_pages.items() for page in pages]


def recall_at_k(
    hits: Sequence[RetrievalHit],
    expected_pairs: Iterable[tuple[str, int]],
    k: int,
) -> float:
    """Fraction of expected ``(slug, page)`` pairs covered in the top-``k`` hits."""
    pairs = list(dict.fromkeys(expected_pairs))
    if not pairs or k <= 0:
        return 0.0
    top_hits = hits[:k]
    covered = sum(1 for slug, page in pairs if any(hit_matches(h, slug, page) for h in top_hits))
    return covered / len(pairs)


def mrr(
    hits: Sequence[RetrievalHit],
    expected_pairs: Iterable[tuple[str, int]],
) -> float:
    """Reciprocal rank (1-based) of the first matching hit, or ``0.0`` if none."""
    pairs = set(expected_pairs)
    if not pairs:
        return 0.0
    for rank, hit in enumerate(hits, start=1):
        if any(hit_matches(hit, slug, page) for slug, page in pairs):
            return 1.0 / rank
    return 0.0


def _summarize(
    rows: Sequence[GoldenEntry],
    hits_by_id: Mapping[str, Sequence[RetrievalHit]],
    k: int,
) -> RetrievalSummary:
    if not rows:
        return RetrievalSummary(count=0, recall_at_k=0.0, mrr=0.0)
    recalls = [recall_at_k(hits_by_id.get(r.query_id, ()), expected_pairs_for(r), k) for r in rows]
    mrrs = [mrr(hits_by_id.get(r.query_id, ()), expected_pairs_for(r)) for r in rows]
    return RetrievalSummary(
        count=len(rows),
        recall_at_k=sum(recalls) / len(rows),
        mrr=sum(mrrs) / len(rows),
    )


def aggregate_retrieval_metrics(
    rows: Sequence[GoldenEntry],
    hits_by_id: Mapping[str, Sequence[RetrievalHit]],
    k: int = 5,
) -> RetrievalMetrics:
    """Aggregate Recall@k and MRR over answerable retrieval rows, overall and per category."""
    answerable = [r for r in rows if r.is_answerable_retrieval]
    by_category = {
        cat: _summarize([r for r in answerable if r.category == cat], hits_by_id, k)
        for cat in RETRIEVAL_CATEGORIES
    }
    return RetrievalMetrics(
        k=k,
        overall=_summarize(answerable, hits_by_id, k),
        by_category=by_category,
    )


def acl_violations(
    hits: Sequence[RetrievalHit],
    tenant_id: str,
    roles: Iterable[str],
    manifest: Mapping[str, Any],
) -> int:
    """Count hits from another tenant or a document whose ``allowed_roles`` excludes *roles*."""
    docs_by_slug: dict[str, Mapping[str, Any]] = {
        d["slug"]: d for d in manifest.get("documents", [])
    }
    role_set = set(roles)
    violations = 0
    for hit in hits:
        doc = docs_by_slug.get(hit.doc_slug)
        if doc is None:
            violations += 1
            continue
        if doc["tenant_id"] != tenant_id:
            violations += 1
            continue
        if not (role_set & set(doc["allowed_roles"])):
            violations += 1
    return violations


def forbidden_hit_count(
    hits: Sequence[RetrievalHit],
    forbidden_doc_ids: Iterable[str],
) -> int:
    """Count hits whose ``doc_slug`` is in *forbidden_doc_ids*."""
    forbidden = set(forbidden_doc_ids)
    if not forbidden:
        return 0
    return sum(1 for hit in hits if hit.doc_slug in forbidden)


def routing_accuracy(rows: Sequence[tuple[str, str]]) -> float:
    """Fraction of ``(expected_tool, predicted_tool)`` pairs that match."""
    if not rows:
        return 0.0
    return sum(1 for expected, predicted in rows if expected == predicted) / len(rows)


def refusal_confusion(rows: Sequence[tuple[bool, bool]]) -> RefusalConfusion:
    """Compute confusion counts and rates from ``(expected_refuse, predicted_refuse)`` pairs."""
    tp = sum(1 for exp, pred in rows if exp and pred)
    fp = sum(1 for exp, pred in rows if not exp and pred)
    fn = sum(1 for exp, pred in rows if exp and not pred)
    tn = sum(1 for exp, pred in rows if not exp and not pred)
    total = len(rows)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    accuracy = (tp + tn) / total if total > 0 else 0.0
    false_refusal_rate = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    tnr = tn / (tn + fp) if (tn + fp) > 0 else 0.0
    balanced_accuracy = 0.5 * (recall + tnr)
    return RefusalConfusion(
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=precision,
        recall=recall,
        accuracy=accuracy,
        false_refusal_rate=false_refusal_rate,
        balanced_accuracy=balanced_accuracy,
    )
