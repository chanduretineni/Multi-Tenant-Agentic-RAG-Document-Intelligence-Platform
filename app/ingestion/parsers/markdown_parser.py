from __future__ import annotations

import re

from app.ingestion.errors import CorruptDocument
from app.ingestion.parsers.base import Block, PageBlocks, ParsedDocument

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE_RE = re.compile(r"^(```|~~~)")
_FRONT_MATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n.*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)", re.DOTALL
)


def _strip_front_matter(text: str) -> str:
    return _FRONT_MATTER_RE.sub("", text, count=1)


class MarkdownParser:
    """Markdown parser: ATX headings build `section_path`; every block is on page 1."""

    def parse(self, data: bytes) -> ParsedDocument:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CorruptDocument(f"Markdown is not valid UTF-8: {exc}") from exc

        stack: list[tuple[int, str]] = []  # (heading level, title)
        blocks: list[Block] = []
        para: list[str] = []
        in_fence = False

        def flush() -> None:
            body = "\n".join(para).strip()
            if body:
                path = " > ".join(title for _, title in stack)
                blocks.append(Block(page_no=1, section_path=path, text=body))
            para.clear()

        for line in _strip_front_matter(text).splitlines():
            if _FENCE_RE.match(line.strip()):
                in_fence = not in_fence
                para.append(line)
                continue
            if in_fence:
                para.append(line)
                continue
            heading = _HEADING_RE.match(line)
            if heading:
                flush()
                level = len(heading.group(1))
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, heading.group(2).strip()))
            elif not line.strip():
                flush()
            else:
                para.append(line.rstrip())
        flush()

        return ParsedDocument(pages=[PageBlocks(page_no=1, blocks=blocks)], page_count=1)
