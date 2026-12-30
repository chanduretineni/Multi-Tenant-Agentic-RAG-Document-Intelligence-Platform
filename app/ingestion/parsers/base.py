from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Block:
    """A run of body text on one page under one section."""

    page_no: int  # 1-based
    section_path: str
    text: str


@dataclass(frozen=True)
class PageBlocks:
    page_no: int  # 1-based
    blocks: list[Block] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedDocument:
    pages: list[PageBlocks]
    page_count: int

    @property
    def blocks(self) -> list[Block]:
        return [block for page in self.pages for block in page.blocks]


class Parser(Protocol):
    """Parser contract; a different PDF backend (e.g. pypdf) only has to satisfy this."""

    def parse(self, data: bytes) -> ParsedDocument: ...
