"""Validate ``evals/golden_dataset.jsonl`` against the committed demo corpus.

Run: ``python -m evals.validate_golden`` (exit 0 on success, 1 listing every violation).
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pymupdf
from pydantic import ValidationError

from evals.schema import REFUSE, ROLES, TENANTS, GoldenEntry

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = REPO_ROOT / "evals" / "golden_dataset.jsonl"
DEFAULT_MANIFEST = REPO_ROOT / "data" / "demo" / "manifest.json"

EXPECTED_COUNTS = {
    "factual": 22,
    "exact_id": 16,
    "multi_hop": 10,
    "unanswerable": 11,
    "acl_blocked": 11,
}
EXPECTED_PER_TENANT = 35
EXPECTED_FACTUAL_TOOLS = {
    "hybrid_rag_retrieval": 14,
    "tenant_stats_lookup": 4,
    "create_compliance_ticket": 4,
}
EXPECTED_UNANSWERABLE_TOOLS = {"hybrid_rag_retrieval": 9, "none": 2}
CATEGORY_TOOLS = {
    "factual": {"hybrid_rag_retrieval", "tenant_stats_lookup", "create_compliance_ticket"},
    "exact_id": {"hybrid_rag_retrieval"},
    "multi_hop": {"hybrid_rag_retrieval"},
    "unanswerable": {"hybrid_rag_retrieval", "none"},
    "acl_blocked": {"hybrid_rag_retrieval"},
}
REFUSE_CATEGORIES = {"unanswerable", "acl_blocked"}
UNANSWERABLE_SHARE = (0.13, 0.17)
MIN_ROLE_ROWS = 8
MIN_COLLISION_ROWS = 6

# Section references (§9.2), acronyms (EAP) and hyphenated IDs (POL-SEC-014, MSA-2024-0117).
_TOKEN_RE = re.compile(r"§\d+(?:\.\d+)*|(?<![A-Za-z0-9-])[A-Z]{2,}(?:-[A-Z0-9]+)*(?![A-Za-z0-9-])")

Manifest = dict[str, Any]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name}:{lineno}: invalid JSON ({exc.msg})") from exc
    return rows


def load_manifest(path: Path = DEFAULT_MANIFEST) -> Manifest:
    data: Manifest = json.loads(path.read_text(encoding="utf-8"))
    return data


@cache
def _page_texts(pdf_path: Path) -> tuple[str, ...]:
    doc: Any = pymupdf.open(str(pdf_path))  # type: ignore[no-untyped-call]
    try:
        return tuple(str(page.get_text()) for page in doc)
    finally:
        doc.close()


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text))


def _is_collision_token(token: str) -> bool:
    return "-" in token and any(c.isdigit() for c in token)


def _visible(doc: dict[str, Any], tenant_id: str, roles: list[str]) -> bool:
    return doc["tenant_id"] == tenant_id and bool(set(roles) & set(doc["allowed_roles"]))


def _check_row(
    e: GoldenEntry,
    docs: dict[str, dict[str, Any]],
    anchor_tokens: set[str],
    root: Path,
) -> list[str]:
    errs: list[str] = []
    q = e.query_id

    if e.expected_tool not in CATEGORY_TOOLS[e.category]:
        errs.append(f"{q}: expected_tool={e.expected_tool!r} not allowed for {e.category}")
    refuse = e.reference_answer == REFUSE
    if (e.category in REFUSE_CATEGORIES) != refuse:
        want = "must" if e.category in REFUSE_CATEGORIES else "must not"
        errs.append(f"{q}: reference_answer {want} be {REFUSE} for {e.category}")

    if e.is_answerable_retrieval:
        if not e.expected_doc_ids:
            errs.append(f"{q}: answerable retrieval row needs expected_doc_ids")
        if set(e.expected_pages) != set(e.expected_doc_ids) or not all(e.expected_pages.values()):
            errs.append(f"{q}: expected_pages must list pages for every expected_doc_id")
    else:
        if e.expected_doc_ids or e.expected_pages:
            errs.append(f"{q}: expected_doc_ids/expected_pages must be empty for this row type")
        if e.evidence_anchor is not None:
            errs.append(f"{q}: evidence_anchor must be null for this row type")

    for slug in e.expected_doc_ids:
        doc = docs.get(slug)
        if doc is None:
            errs.append(f"{q}: expected_doc_id {slug!r} not in manifest")
        elif not _visible(doc, e.tenant_id, e.roles):
            errs.append(f"{q}: expected_doc_id {slug!r} is not visible to {e.tenant_id}/{e.roles}")
    for slug in e.forbidden_doc_ids:
        doc = docs.get(slug)
        if doc is None:
            errs.append(f"{q}: forbidden_doc_id {slug!r} not in manifest")
        elif _visible(doc, e.tenant_id, e.roles):
            errs.append(f"{q}: forbidden_doc_id {slug!r} is visible to {e.tenant_id}/{e.roles}")

    pairs = {(slug, page) for slug, pages in e.expected_pages.items() for page in pages}
    if e.category == "multi_hop" and len(pairs) < 2:
        errs.append(f"{q}: multi_hop needs >= 2 (doc, page) pairs, got {len(pairs)}")

    anchor_found = False
    for slug, page in sorted(pairs):
        doc = docs.get(slug)
        if doc is None:
            continue
        if not 1 <= page <= doc["page_count"]:
            errs.append(f"{q}: page {page} out of range for {slug} (1..{doc['page_count']})")
            continue
        if e.evidence_anchor and e.evidence_anchor in _page_texts(root / doc["path"])[page - 1]:
            anchor_found = True
    if e.evidence_anchor and pairs and not anchor_found:
        errs.append(f"{q}: evidence_anchor not found verbatim on any expected page")

    if e.category == "exact_id" and not _tokens(e.query) & (
        anchor_tokens | _tokens(e.evidence_anchor or "")
    ):
        errs.append(f"{q}: exact_id query has no token present in a manifest anchor")
    return errs


def _check_dataset(entries: list[GoldenEntry], manifest: Manifest) -> list[str]:
    errs: list[str] = []
    n = len(entries)

    counts: Counter[str] = Counter(e.category for e in entries)
    for cat, want in EXPECTED_COUNTS.items():
        if counts[cat] != want:
            errs.append(f"category {cat}: expected {want} rows, got {counts[cat]}")
    tenants = Counter(e.tenant_id for e in entries)
    for tenant in TENANTS:
        if tenants[tenant] != EXPECTED_PER_TENANT:
            errs.append(
                f"tenant {tenant}: expected {EXPECTED_PER_TENANT} rows, got {tenants[tenant]}"
            )

    share = counts["unanswerable"] / n if n else 0.0
    if not UNANSWERABLE_SHARE[0] <= share <= UNANSWERABLE_SHARE[1]:
        errs.append(f"unanswerable share {share:.1%} outside 13%..17%")

    tools = Counter(e.expected_tool for e in entries if e.category == "factual")
    if dict(tools) != EXPECTED_FACTUAL_TOOLS:
        errs.append(f"factual tool split {dict(tools)} != {EXPECTED_FACTUAL_TOOLS}")
    u_tools = Counter(e.expected_tool for e in entries if e.category == "unanswerable")
    if dict(u_tools) != EXPECTED_UNANSWERABLE_TOOLS:
        errs.append(f"unanswerable tool split {dict(u_tools)} != {EXPECTED_UNANSWERABLE_TOOLS}")

    for role in ROLES:
        rows = [e for e in entries if role in e.roles]
        if len(rows) < MIN_ROLE_ROWS:
            errs.append(f"role {role}: {len(rows)} rows < {MIN_ROLE_ROWS}")
        for tenant in TENANTS:
            if not any(e.tenant_id == tenant for e in rows):
                errs.append(f"role {role} unused for tenant {tenant}")

    per_tenant: dict[str, set[str]] = {t: set() for t in TENANTS}
    for fact in manifest["facts"]:
        per_tenant[fact["tenant_id"]] |= _tokens(fact["anchor"])
    shared = {t for t in per_tenant[TENANTS[0]] & per_tenant[TENANTS[1]] if _is_collision_token(t)}
    collisions = [e for e in entries if e.category == "exact_id" and _tokens(e.query) & shared]
    if len(collisions) < MIN_COLLISION_ROWS:
        errs.append(
            f"cross-tenant ID-collision exact_id rows: {len(collisions)} < {MIN_COLLISION_ROWS}"
        )
    return errs


def validate_rows(
    raw_rows: list[dict[str, Any]], manifest: Manifest, root: Path = REPO_ROOT
) -> list[str]:
    """Return every violation found (empty list means the dataset is valid)."""
    errs: list[str] = []
    entries: list[GoldenEntry] = []
    for i, raw in enumerate(raw_rows, start=1):
        try:
            entries.append(GoldenEntry.model_validate(raw))
        except ValidationError as exc:
            label = raw.get("query_id", f"row {i}") if isinstance(raw, dict) else f"row {i}"
            detail = "; ".join(
                f"{'.'.join(map(str, d['loc'])) or 'row'}: {d['msg']}" for d in exc.errors()
            )
            errs.append(f"{label}: schema: {detail}")

    for qid, c in Counter(e.query_id for e in entries).items():
        if c > 1:
            errs.append(f"duplicate query_id {qid} ({c} rows)")

    docs = {d["slug"]: d for d in manifest["documents"]}
    anchor_tokens: set[str] = set()
    for fact in manifest["facts"]:
        anchor_tokens |= _tokens(fact["anchor"])
    for e in entries:
        errs.extend(_check_row(e, docs, anchor_tokens, root))
    errs.extend(_check_dataset(entries, manifest))
    return errs


def _summary(raw_rows: list[dict[str, Any]]) -> str:
    entries = [GoldenEntry.model_validate(r) for r in raw_rows]
    cats = Counter(e.category for e in entries)
    tenants = Counter(e.tenant_id for e in entries)
    roles = {r: sum(r in e.roles for e in entries) for r in ROLES}
    share = cats["unanswerable"] / len(entries)
    return (
        f"Golden dataset OK: {len(entries)} rows\n"
        f"  categories: {dict(cats)}\n"
        f"  tenants: {dict(tenants)}\n"
        f"  roles (rows containing role): {roles}\n"
        f"  unanswerable share: {share:.1%}"
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    dataset = Path(args[0]) if args else DEFAULT_DATASET
    manifest = load_manifest()
    try:
        raw_rows = load_jsonl(dataset)
    except ValueError as exc:
        print(f"FAIL: {exc}")
        return 1
    errs = validate_rows(raw_rows, manifest)
    if errs:
        print(f"FAIL: {len(errs)} violation(s) in {dataset.name}")
        for err in errs:
            print(f"  - {err}")
        return 1
    print(_summary(raw_rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
