"""Deterministic PDF rendering for the demo corpus.

One section == one page (explicit ``PageBreak``), so every planted fact has a known page.
Typography matches the P1-T08 heading heuristic: H1 16 pt bold, H2 13 pt bold, body 10.5 pt.
No timestamps or randomness: ``rl_config.invariant = 1`` fixes dates and document IDs.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, replace
from xml.sax.saxutils import escape

from reportlab import rl_config

rl_config.invariant = 1  # fixed timestamps/IDs -> byte-identical output

from reportlab.lib.pagesizes import LETTER  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.platypus import (  # noqa: E402
    Flowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
)

H1 = ParagraphStyle("H1", fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=10)
H2 = ParagraphStyle(
    "H2", fontName="Helvetica-Bold", fontSize=13, leading=16, spaceBefore=4, spaceAfter=6
)
BODY = ParagraphStyle("Body", fontName="Helvetica", fontSize=10.5, leading=14, spaceAfter=7)


@dataclass(frozen=True)
class Fact:
    fact_id: str
    anchor: str  # exact substring, planted at the start of a paragraph so it never wraps


@dataclass(frozen=True)
class Section:
    """One page: an H1 title plus H2 clauses whose body paragraphs are separated by blank lines."""

    title: str
    clauses: tuple[tuple[str, str], ...]
    facts: tuple[Fact, ...] = ()


@dataclass(frozen=True)
class DocSpec:
    tenant_id: str
    slug: str
    title: str
    allowed_roles: tuple[str, ...]
    sections: tuple[Section, ...]

    @property
    def filename(self) -> str:
        return f"{self.slug}.pdf"


def sec(
    title: str,
    clauses: list[tuple[str, str]],
    facts: list[tuple[str, str]] | None = None,
) -> Section:
    return Section(
        title=title,
        clauses=tuple(clauses),
        facts=tuple(Fact(fid, anchor) for fid, anchor in (facts or [])),
    )


def with_extra_clauses(spec: DocSpec, extra: dict[int, list[tuple[str, str]]]) -> DocSpec:
    """Append distractor H2 clauses to sections (0-based index == page); page count is unchanged."""
    sections = tuple(
        replace(section, clauses=section.clauses + tuple(extra.get(index, ())))
        for index, section in enumerate(spec.sections)
    )
    return replace(spec, sections=sections)


def build_pdf(spec: DocSpec) -> bytes:
    story: list[Flowable] = []
    for index, section in enumerate(spec.sections):
        if index:
            story.append(PageBreak())
        story.append(Paragraph(escape(section.title), H1))
        for heading, text in section.clauses:
            story.append(Paragraph(escape(heading), H2))
            for para in text.split("\n\n"):
                story.append(Paragraph(escape(para.strip()), BODY))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=64,
        rightMargin=64,
        topMargin=60,
        bottomMargin=60,
        title=spec.title,
        author="Demo Corpus Generator",
        invariant=1,
    )
    doc.build(story)
    return buf.getvalue()
