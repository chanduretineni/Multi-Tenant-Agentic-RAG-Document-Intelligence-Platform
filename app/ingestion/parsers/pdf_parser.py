from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pymupdf

from app.ingestion.errors import CorruptDocument, NoExtractableText
from app.ingestion.parsers.base import Block, PageBlocks, ParsedDocument

MIN_TEXT_CHARS = 50
HEADING_SIZE_RATIO = 1.15
MAX_BOLD_HEADING_CHARS = 120
_BOLD_FLAG = 16  # pymupdf span flag bit for bold
_SIZE_EPSILON = 0.01


@dataclass(frozen=True)
class _Line:
    text: str
    size: float
    bold: bool


def _to_line(raw_line: dict[str, Any]) -> _Line | None:
    spans = [s for s in raw_line.get("spans", []) if str(s.get("text", "")).strip()]
    if not spans:
        return None
    text = " ".join("".join(str(s["text"]) for s in spans).split())
    size = max(float(s["size"]) for s in spans)
    bold = all(
        bool(int(s.get("flags", 0)) & _BOLD_FLAG) or "bold" in str(s.get("font", "")).lower()
        for s in spans
    )
    return _Line(text=text, size=size, bold=bold)


def _page_lines(page: Any) -> list[list[_Line]]:
    """Text lines of a page, grouped by pymupdf text block (blocks keep paragraphs together)."""
    grouped: list[list[_Line]] = []
    for raw_block in page.get_text("dict").get("blocks", []):
        if raw_block.get("type") != 0:
            continue
        lines = [ln for ln in map(_to_line, raw_block.get("lines", [])) if ln is not None]
        if lines:
            grouped.append(lines)
    return grouped


def _body_profile(blocks: list[list[_Line]]) -> tuple[float, bool]:
    """Return (char-weighted median font size, whether most characters are bold)."""
    weighted = sorted((ln.size, len(ln.text)) for block in blocks for ln in block)
    total = sum(n for _, n in weighted)
    if total == 0:
        return 0.0, False
    acc = 0
    median = weighted[-1][0]
    for size, n in weighted:
        acc += n
        if acc * 2 >= total:
            median = size
            break
    bold_chars = sum(len(ln.text) for block in blocks for ln in block if ln.bold)
    return median, bold_chars * 2 > total


def _flush(
    body: list[str], blocks: list[Block], stack: list[tuple[float, str]], page_no: int
) -> None:
    text = " ".join(body).strip()
    if text:
        path = " > ".join(title for _, title in stack)
        blocks.append(Block(page_no=page_no, section_path=path, text=text))
    body.clear()


class PdfParser:
    """PDF parser using pymupdf; headings are detected from font size / bold weight."""

    def parse(self, data: bytes) -> ParsedDocument:
        try:
            pages, page_count, total_chars = self._extract(data)
        except Exception as exc:
            raise CorruptDocument(f"Unable to open or read PDF: {exc}") from exc
        if total_chars < MIN_TEXT_CHARS:
            raise NoExtractableText(
                f"PDF has {total_chars} extractable characters (< {MIN_TEXT_CHARS}); "
                "scanned/image-only PDFs are not supported"
            )
        return ParsedDocument(pages=pages, page_count=page_count)

    @staticmethod
    def _extract(data: bytes) -> tuple[list[PageBlocks], int, int]:
        doc: Any = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
        try:
            if doc.needs_pass:
                raise ValueError("PDF is password protected")
            stack: list[tuple[float, str]] = []  # (font size, heading text), largest first
            pages: list[PageBlocks] = []
            total_chars = 0
            for index in range(doc.page_count):
                page_no = index + 1
                grouped = _page_lines(doc.load_page(index))
                total_chars += sum(len(ln.text) for block in grouped for ln in block)
                body_size, mostly_bold = _body_profile(grouped)
                blocks: list[Block] = []

                for lines in grouped:
                    body: list[str] = []
                    last_heading_size: float | None = None
                    for ln in lines:
                        is_heading = ln.size >= HEADING_SIZE_RATIO * body_size or (
                            ln.bold
                            and not mostly_bold
                            and len(ln.text) <= MAX_BOLD_HEADING_CHARS
                            and not ln.text.endswith(".")
                        )
                        if not is_heading:
                            body.append(ln.text)
                            last_heading_size = None
                            continue
                        _flush(body, blocks, stack, page_no)
                        if last_heading_size is not None and abs(last_heading_size - ln.size) < (
                            _SIZE_EPSILON
                        ):
                            # wrapped heading: continuation of the previous heading line
                            stack[-1] = (stack[-1][0], f"{stack[-1][1]} {ln.text}")
                        else:
                            while stack and stack[-1][0] <= ln.size + _SIZE_EPSILON:
                                stack.pop()
                            stack.append((ln.size, ln.text))
                        last_heading_size = ln.size
                    _flush(body, blocks, stack, page_no)
                pages.append(PageBlocks(page_no=page_no, blocks=blocks))
            return pages, doc.page_count, total_chars
        finally:
            doc.close()
