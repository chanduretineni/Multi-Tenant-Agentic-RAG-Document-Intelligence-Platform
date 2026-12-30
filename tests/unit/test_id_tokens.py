from __future__ import annotations

import pytest

from app.ingestion.id_tokens import extract_ids, normalize_id

pytestmark = pytest.mark.unit


def test_extract_ids_finds_policy_ids_and_acronyms_in_order() -> None:
    text = "See POL-SEC-014 and GDPR; POL-SEC-019 supersedes POL-SEC-014."
    assert extract_ids(text) == ["POL-SEC-014", "GDPR", "POL-SEC-019"]


def test_normalize_id_strips_hyphens() -> None:
    assert normalize_id("POL-SEC-014") == "POLSEC014"
