from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.errors import CorruptDocument, PermanentIngestionError
from app.ingestion.parsers.markdown_parser import MarkdownParser

pytestmark = pytest.mark.unit


def _parse(text: str) -> list[tuple[str, str]]:
    doc = MarkdownParser().parse(text.encode("utf-8"))
    assert all(b.page_no == 1 for b in doc.blocks)
    assert doc.page_count == 1
    return [(b.section_path, b.text) for b in doc.blocks]


def test_atx_headings_build_section_path() -> None:
    md = "# Top\n\nintro\n\n## Sub A\n\nbody a\n\n### Deep\n\nbody deep\n\n## Sub B\n\nbody b\n"
    assert _parse(md) == [
        ("Top", "intro"),
        ("Top > Sub A", "body a"),
        ("Top > Sub A > Deep", "body deep"),
        ("Top > Sub B", "body b"),
    ]


def test_text_before_first_heading_has_empty_path() -> None:
    assert _parse("preface\n\n# H\n\nbody") == [("", "preface"), ("H", "body")]


def test_front_matter_is_stripped() -> None:
    md = "---\ntitle: X\ntags: [a]\n---\n# Real\n\ntext\n"
    assert _parse(md) == [("Real", "text")]


def test_closing_hashes_and_skipped_levels() -> None:
    assert _parse("# A ##\n\n### C\n\nx") == [("A > C", "x")]


def test_code_fence_hash_lines_are_not_headings() -> None:
    md = "# H\n\n```\n# not a heading\n\nstill code\n```\n"
    ((path, text),) = _parse(md)
    assert path == "H"
    assert "# not a heading" in text
    assert "still code" in text


def test_invalid_utf8_is_permanent_error() -> None:
    with pytest.raises(CorruptDocument) as info:
        MarkdownParser().parse(b"\xff\xfe\x00bad")
    assert isinstance(info.value, PermanentIngestionError)


def test_fixture_markdown() -> None:
    data = (Path(__file__).resolve().parent.parent / "fixtures" / "sample_policy.md").read_bytes()
    blocks = MarkdownParser().parse(data).blocks
    pol14 = next(b for b in blocks if "POL-SEC-014" in b.text)
    assert pol14.section_path == "Information Security Policy > Password Rotation"
