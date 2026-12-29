from __future__ import annotations

from dataclasses import dataclass

from app.config import get_settings
from app.ingestion.parsers.base import Block

_SEPARATORS = ["\n\n", "\n", ". ", " "]
_BLOCK_JOINER = "\n\n"


@dataclass(frozen=True)
class ChunkDraft:
    chunk_index: int
    page_start: int
    page_end: int
    section_path: str
    content: str  # raw text as stored in `chunks.content`
    embedding_input: str  # text sent to the embedder; never stored
    token_estimate: int


def build_embedding_input(doc_title: str, section_path: str, content: str) -> str:
    return f"{doc_title} > {section_path}\n{content}"


def _merge_pieces(parts: list[str], sep: str, size: int) -> list[str]:
    merged: list[str] = []
    current = ""
    for part in parts:
        candidate = part if not current else f"{current}{sep}{part}"
        if len(candidate) <= size:
            current = candidate
            continue
        if current:
            merged.append(current)
        current = part
    if current:
        merged.append(current)
    return merged


def _split_recursive(text: str, size: int, separators: list[str]) -> list[str]:
    """Split text into pieces of at most `size` chars, preferring the coarsest separator."""
    if len(text) <= size:
        return [text]
    if not separators:
        return [text[i : i + size] for i in range(0, len(text), size)]
    sep, rest = separators[0], separators[1:]
    parts = [p for p in text.split(sep) if p.strip()]
    if len(parts) <= 1:
        return _split_recursive(text, size, rest)
    pieces: list[str] = []
    for merged in _merge_pieces(parts, sep, size):
        pieces.extend(_split_recursive(merged, size, rest))
    return pieces


def _overlap_tail(previous: str, overlap: int) -> str:
    if overlap <= 0:
        return ""
    tail = previous[-overlap:]
    if len(previous) > overlap and not previous[-overlap - 1].isspace():
        cut = tail.find(" ")
        tail = tail[cut + 1 :] if cut != -1 else ""
    return tail.strip()


def _split_oversize(text: str, piece_size: int, overlap: int) -> list[str]:
    pieces = [p.strip() for p in _split_recursive(text, piece_size, _SEPARATORS) if p.strip()]
    out: list[str] = []
    for i, piece in enumerate(pieces):
        tail = _overlap_tail(pieces[i - 1], overlap) if i > 0 else ""
        out.append(f"{tail} {piece}" if tail else piece)
    return out


def chunk_blocks(
    blocks: list[Block],
    doc_title: str,
    target: int | None = None,
    max_: int | None = None,
    overlap: int | None = None,
) -> list[ChunkDraft]:
    """Group blocks into chunks without ever crossing a `section_path` boundary."""
    settings = get_settings()
    target = settings.CHUNK_TARGET_CHARS if target is None else target
    max_ = settings.CHUNK_MAX_CHARS if max_ is None else max_
    overlap = settings.CHUNK_OVERLAP_CHARS if overlap is None else overlap
    overlap = max(0, min(overlap, max_ // 2))
    piece_size = max(1, min(target, max_ - overlap - 1))

    drafts: list[ChunkDraft] = []

    def emit(section_path: str, content: str, page_start: int, page_end: int) -> None:
        drafts.append(
            ChunkDraft(
                chunk_index=len(drafts),
                page_start=page_start,
                page_end=page_end,
                section_path=section_path,
                content=content,
                embedding_input=build_embedding_input(doc_title, section_path, content),
                token_estimate=max(1, len(content) // 4),
            )
        )

    # consecutive blocks sharing a section_path form one group
    groups: list[list[Block]] = []
    for block in blocks:
        if not block.text.strip():
            continue
        if groups and groups[-1][0].section_path == block.section_path:
            groups[-1].append(block)
        else:
            groups.append([block])

    def flush(pending: list[Block]) -> None:
        if pending:
            emit(
                pending[0].section_path,
                _BLOCK_JOINER.join(b.text.strip() for b in pending),
                min(b.page_no for b in pending),
                max(b.page_no for b in pending),
            )
        pending.clear()

    for group in groups:
        pending: list[Block] = []
        for block in group:
            text = block.text.strip()
            if len(text) > max_:
                flush(pending)
                for piece in _split_oversize(text, piece_size, overlap):
                    emit(block.section_path, piece, block.page_no, block.page_no)
                continue
            pending_len = len(_BLOCK_JOINER.join(b.text.strip() for b in pending))
            if pending and pending_len + len(_BLOCK_JOINER) + len(text) > target:
                flush(pending)
            pending.append(block)
        flush(pending)

    return drafts
