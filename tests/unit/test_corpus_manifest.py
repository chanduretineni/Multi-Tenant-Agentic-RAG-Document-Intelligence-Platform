from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from app.ingestion.parsers.pdf_parser import PdfParser

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((REPO_ROOT / "data" / "demo" / "manifest.json").read_text(encoding="utf-8"))
DOCUMENTS: list[dict[str, Any]] = MANIFEST["documents"]
FACTS: list[dict[str, Any]] = MANIFEST["facts"]
DOCS_BY_SLUG = {d["slug"]: d for d in DOCUMENTS}


def _pdf_bytes(doc: dict[str, Any]) -> bytes:
    return (REPO_ROOT / doc["path"]).read_bytes()


def _page_text(slug: str, page: int) -> str:
    pdf: Any = pymupdf.open(stream=_pdf_bytes(DOCS_BY_SLUG[slug]), filetype="pdf")  # type: ignore[no-untyped-call]
    try:
        return str(pdf[page - 1].get_text())
    finally:
        pdf.close()


def _fact(tenant: str, suffix: str) -> dict[str, Any]:
    return next(f for f in FACTS if f["fact_id"] == f"{tenant}.{suffix}")


def test_manifest_has_ten_documents_five_per_tenant() -> None:
    assert len(DOCUMENTS) == 10
    for tenant in ("acme_corp", "globex_inc"):
        assert sum(1 for d in DOCUMENTS if d["tenant_id"] == tenant) == 5
    assert all("\\" not in d["path"] and not Path(d["path"]).is_absolute() for d in DOCUMENTS)


@pytest.mark.parametrize("doc", DOCUMENTS, ids=lambda d: d["slug"])
def test_pdf_exists_with_recorded_page_count_and_sha(doc: dict[str, Any]) -> None:
    data = _pdf_bytes(doc)
    assert hashlib.sha256(data).hexdigest() == doc["sha256"]
    assert 4 <= doc["page_count"] <= 8
    pdf: Any = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    try:
        assert pdf.page_count == doc["page_count"]
    finally:
        pdf.close()


def test_every_fact_anchor_is_on_its_page() -> None:
    assert len(FACTS) >= 40
    assert len({f["fact_id"] for f in FACTS}) == len(FACTS)
    for fact in FACTS:
        doc = DOCS_BY_SLUG[fact["slug"]]
        assert doc["tenant_id"] == fact["tenant_id"]
        assert 1 <= fact["page"] <= doc["page_count"]
        assert fact["anchor"] in _page_text(fact["slug"], fact["page"]), fact["fact_id"]


def test_cross_tenant_id_collisions_with_different_thresholds() -> None:
    sec_a = _fact("acme_corp", "sec-014-rotation")["anchor"]
    sec_g = _fact("globex_inc", "sec-014-rotation")["anchor"]
    assert "POL-SEC-014" in sec_a and "90 days" in sec_a
    assert "POL-SEC-014" in sec_g and "60 days" in sec_g
    assert "365 days" in _fact("globex_inc", "sec-019-rotation")["anchor"]
    assert "180 days" in _fact("acme_corp", "sec-019-rotation")["anchor"]
    assert "7 years" in _fact("acme_corp", "prv-003-financial")["anchor"]
    assert "5 years" in _fact("globex_inc", "prv-003-financial")["anchor"]
    for tenant, slug in (
        ("acme_corp", "acme-compensation-and-disciplinary-policy"),
        ("globex_inc", "globex-compensation-and-disciplinary-policy"),
    ):
        hr = [f for f in FACTS if f["tenant_id"] == tenant and "POL-HR-031" in f["anchor"]]
        assert hr and all(f["slug"] == slug for f in hr)


def test_role_sets_cover_all_roles_in_both_tenants() -> None:
    for tenant in ("acme_corp", "globex_inc"):
        docs = [d for d in DOCUMENTS if d["tenant_id"] == tenant]
        assert {r for d in docs for r in d["allowed_roles"]} >= {"employee", "hr_admin", "legal"}
    assert DOCS_BY_SLUG["acme-compensation-and-disciplinary-policy"]["allowed_roles"] == [
        "hr_admin"
    ]
    assert DOCS_BY_SLUG["globex-compensation-and-disciplinary-policy"]["allowed_roles"] == [
        "hr_admin"
    ]
    assert DOCS_BY_SLUG["acme-vendor-msa-northwind"]["allowed_roles"] == ["legal"]
    assert DOCS_BY_SLUG["globex-supplier-agreement-initech"]["allowed_roles"] == ["legal"]
    assert (
        "employee" not in DOCS_BY_SLUG["globex-data-retention-and-privacy-policy"]["allowed_roles"]
    )


def test_pdf_parser_extracts_section_paths_from_generated_pdf() -> None:
    parsed = PdfParser().parse(_pdf_bytes(DOCS_BY_SLUG["acme-information-security-policy"]))
    assert parsed.page_count == 6
    paths = [b.section_path for page in parsed.pages for b in page.blocks]
    assert paths and all(paths)
    assert any("POL-SEC-014" in p for p in paths)
