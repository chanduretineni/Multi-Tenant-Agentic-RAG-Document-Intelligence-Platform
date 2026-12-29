from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate

from app.ingestion.errors import CorruptDocument, NoExtractableText, PermanentIngestionError
from app.ingestion.parsers.pdf_parser import PdfParser

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

H1 = ParagraphStyle("H1", fontName="Helvetica-Bold", fontSize=18, leading=22)
H2 = ParagraphStyle("H2", fontName="Helvetica-Bold", fontSize=14, leading=18)
BODY = ParagraphStyle("Body", fontName="Helvetica", fontSize=10, leading=14)


def _build(pages: list[list[tuple[ParagraphStyle, str]]]) -> bytes:
    buf = io.BytesIO()
    story: list[Any] = []
    for i, page in enumerate(pages):
        story.extend(Paragraph(text, style) for style, text in page)
        if i < len(pages) - 1:
            story.append(PageBreak())
    SimpleDocTemplate(buf, pagesize=LETTER).build(story)
    return buf.getvalue()


def test_headings_build_section_path_and_pages_are_one_based() -> None:
    data = _build(
        [
            [
                (H1, "4. Access Control"),
                (BODY, "Intro paragraph about access control for every employee."),
                (H2, "4.1 Accounts"),
                (BODY, "Accounts are created on request and reviewed quarterly by owners."),
                (H2, "4.2 Passwords"),
                (BODY, "Passwords rotate every ninety days and must be fourteen characters."),
            ],
            [
                (BODY, "Continuation text that still belongs to the passwords section above."),
                (H1, "5. Incidents"),
                (BODY, "Report incidents to the security team within twenty four hours."),
            ],
        ]
    )
    doc = PdfParser().parse(data)
    assert doc.page_count == 2
    assert [p.page_no for p in doc.pages] == [1, 2]
    by_text = {b.text.split()[0]: b for b in doc.blocks}
    assert by_text["Intro"].section_path == "4. Access Control"
    assert by_text["Accounts"].section_path == "4. Access Control > 4.1 Accounts"
    assert by_text["Passwords"].section_path == "4. Access Control > 4.2 Passwords"
    assert by_text["Passwords"].page_no == 1
    assert by_text["Continuation"].section_path == "4. Access Control > 4.2 Passwords"
    assert by_text["Continuation"].page_no == 2
    assert by_text["Report"].section_path == "5. Incidents"
    assert by_text["Report"].page_no == 2


def test_fixture_policy_ids_on_expected_pages() -> None:
    doc = PdfParser().parse((FIXTURES / "sample_policy.pdf").read_bytes())
    assert doc.page_count == 3
    page_of = {
        marker: b.page_no
        for b in doc.blocks
        for marker in ("POL-SEC-014", "POL-SEC-019")
        if marker in b.text
    }
    assert page_of == {"POL-SEC-014": 1, "POL-SEC-019": 3}
    pol14 = next(b for b in doc.blocks if "POL-SEC-014" in b.text)
    assert pol14.section_path == "Information Security Policy > 2. Password Rotation"


def test_corrupt_bytes_raise_corrupt_document() -> None:
    with pytest.raises(CorruptDocument):
        PdfParser().parse((FIXTURES / "corrupt.pdf").read_bytes())
    with pytest.raises(CorruptDocument):
        PdfParser().parse(b"definitely not a pdf")


def test_image_only_pdf_raises_no_extractable_text() -> None:
    with pytest.raises(NoExtractableText):
        PdfParser().parse((FIXTURES / "image_only.pdf").read_bytes())


def test_errors_are_permanent() -> None:
    assert issubclass(CorruptDocument, PermanentIngestionError)
    assert issubclass(NoExtractableText, PermanentIngestionError)
