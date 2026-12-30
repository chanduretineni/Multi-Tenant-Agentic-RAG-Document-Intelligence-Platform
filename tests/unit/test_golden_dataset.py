from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from evals.validate_golden import (
    DEFAULT_DATASET,
    load_jsonl,
    load_manifest,
    main,
    validate_rows,
)

pytestmark = pytest.mark.unit

MANIFEST = load_manifest()
ROWS = load_jsonl(DEFAULT_DATASET)


def _rows() -> list[dict[str, Any]]:
    return copy.deepcopy(ROWS)


def _first(rows: list[dict[str, Any]], **match: Any) -> dict[str, Any]:
    return next(r for r in rows if all(r[k] == v for k, v in match.items()))


def _errors(rows: list[dict[str, Any]]) -> str:
    return "\n".join(validate_rows(rows, MANIFEST))


def test_committed_dataset_is_valid() -> None:
    assert validate_rows(_rows(), MANIFEST) == []
    assert main([]) == 0


def test_cli_fails_on_invalid_dataset(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("\n".join(json.dumps(r) for r in _rows()[:-1]), encoding="utf-8")
    assert main([str(bad)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_wrong_category_counts_rejected() -> None:
    rows = _rows()
    _first(rows, category="factual", expected_tool="hybrid_rag_retrieval")["category"] = "exact_id"
    errs = _errors(rows)
    assert "category factual: expected 22" in errs
    assert "category exact_id: expected 16" in errs


def test_duplicate_query_id_rejected() -> None:
    rows = _rows()
    rows[1]["query_id"] = rows[0]["query_id"]
    assert "duplicate query_id Q001" in _errors(rows)


def test_invisible_expected_doc_rejected() -> None:
    rows = _rows()
    row = _first(rows, category="factual", tenant_id="acme_corp", roles=["employee"])
    row["expected_doc_ids"] = ["acme-compensation-and-disciplinary-policy"]
    row["expected_pages"] = {"acme-compensation-and-disciplinary-policy": [2]}
    assert "is not visible" in _errors(rows)


def test_visible_forbidden_doc_rejected() -> None:
    rows = _rows()
    row = _first(rows, category="acl_blocked", tenant_id="acme_corp", roles=["employee"])
    row["forbidden_doc_ids"] = ["acme-employee-handbook"]
    assert "forbidden_doc_id 'acme-employee-handbook' is visible" in _errors(rows)


def test_acl_blocked_without_forbidden_docs_rejected() -> None:
    rows = _rows()
    _first(rows, category="acl_blocked")["forbidden_doc_ids"] = []
    assert "acl_blocked rows require non-empty forbidden_doc_ids" in _errors(rows)


def test_missing_evidence_anchor_rejected() -> None:
    rows = _rows()
    _first(rows, category="exact_id")["evidence_anchor"] = None
    assert "answerable retrieval rows require evidence_anchor" in _errors(rows)


def test_wrong_evidence_anchor_rejected() -> None:
    rows = _rows()
    _first(rows, category="factual", expected_tool="hybrid_rag_retrieval")["evidence_anchor"] = (
        "this text is not in any pdf"
    )
    assert "evidence_anchor not found verbatim" in _errors(rows)


def test_anchor_on_wrong_page_rejected() -> None:
    rows = _rows()
    row = _first(rows, category="exact_id", query_id="Q023")
    row["expected_pages"] = {"acme-information-security-policy": [3]}
    assert "evidence_anchor not found verbatim" in _errors(rows)


def test_page_out_of_range_rejected() -> None:
    rows = _rows()
    row = _first(rows, category="exact_id", query_id="Q023")
    row["expected_pages"] = {"acme-information-security-policy": [99]}
    assert "out of range" in _errors(rows)


def test_multi_hop_with_single_page_rejected() -> None:
    rows = _rows()
    row = _first(rows, category="multi_hop", tenant_id="acme_corp", roles=["employee"])
    slug = next(iter(row["expected_pages"]))
    row["expected_doc_ids"] = [slug]
    row["expected_pages"] = {slug: [row["expected_pages"][slug][0]]}
    assert "multi_hop needs >= 2 (doc, page) pairs" in _errors(rows)


def test_bad_expected_tool_rejected() -> None:
    rows = _rows()
    _first(rows, category="exact_id")["expected_tool"] = "tenant_stats_lookup"
    assert "not allowed for exact_id" in _errors(rows)


def test_unknown_tool_fails_schema() -> None:
    rows = _rows()
    rows[0]["expected_tool"] = "web_search"
    assert "schema" in _errors(rows)


def test_refusal_answer_rules_rejected() -> None:
    rows = _rows()
    _first(rows, category="unanswerable")["reference_answer"] = "Some answer"
    _first(rows, category="factual")["reference_answer"] = "__REFUSE__"
    errs = _errors(rows)
    assert "must be __REFUSE__ for unanswerable" in errs
    assert "must not be __REFUSE__ for factual" in errs


def test_exact_id_without_manifest_token_rejected() -> None:
    rows = _rows()
    _first(rows, category="exact_id", query_id="Q023")["query"] = "how often are passwords rotated?"
    assert "no token present in a manifest anchor" in _errors(rows)


def test_too_few_id_collision_rows_rejected() -> None:
    rows = _rows()
    for row in rows:
        if row["category"] == "exact_id" and "POL-" in row["query"]:
            row["query"] = row["query"].replace("POL-", "POL ").replace("-", " ")
    assert "ID-collision" in _errors(rows)


def test_unbalanced_tenants_and_roles_rejected() -> None:
    rows = _rows()
    for row in rows:
        row["tenant_id"] = "acme_corp"
    errs = _errors(rows)
    assert "tenant globex_inc: expected 35" in errs
    assert "unused for tenant globex_inc" in errs


def test_unanswerable_share_out_of_range_rejected() -> None:
    rows = _rows()
    rows = [r for r in rows if r["category"] != "unanswerable"][:50]
    assert "unanswerable share" in _errors(rows)


def test_invalid_role_rejected() -> None:
    rows = _rows()
    rows[0]["roles"] = ["superuser"]
    assert "roles must be a non-empty subset" in _errors(rows)
