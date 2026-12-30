from __future__ import annotations

import pytest

from app.ingestion.chunker import ChunkDraft, chunk_blocks
from app.ingestion.parsers.base import Block

pytestmark = pytest.mark.unit

TARGET, MAX, OVERLAP = 200, 300, 40


def _chunk(blocks: list[Block], title: str = "Doc") -> list[ChunkDraft]:
    return chunk_blocks(blocks, title, target=TARGET, max_=MAX, overlap=OVERLAP)


def _long_text(words: int) -> str:
    return " ".join(f"word{i:03d}" for i in range(words))


def test_never_crosses_section_boundary() -> None:
    blocks = [
        Block(1, "A", "alpha one."),
        Block(1, "A", "alpha two."),
        Block(1, "A > B", "beta one."),
        Block(2, "A > B", "beta two."),
        Block(2, "C", "gamma."),
    ]
    chunks = _chunk(blocks)
    assert [c.section_path for c in chunks] == ["A", "A > B", "C"]
    assert "beta" not in chunks[0].content
    assert "alpha" not in chunks[1].content


def test_small_blocks_merge_up_to_target_then_split() -> None:
    blocks = [Block(1, "S", "x" * 90) for _ in range(5)]
    chunks = _chunk(blocks)
    assert all(len(c.content) <= TARGET for c in chunks)
    assert len(chunks) == 3  # 2 + 2 + 1 blocks
    assert [c.chunk_index for c in chunks] == [0, 1, 2]


def test_page_range_tracks_min_and_max() -> None:
    blocks = [Block(2, "S", "a" * 50), Block(3, "S", "b" * 50), Block(4, "S", "c" * 50)]
    (chunk,) = _chunk(blocks)
    assert (chunk.page_start, chunk.page_end) == (2, 4)


def test_oversize_block_split_honors_max_and_overlap() -> None:
    text = _long_text(200)  # ~1600 chars
    chunks = _chunk([Block(5, "S", text)])
    assert len(chunks) > 3
    assert all(len(c.content) <= MAX for c in chunks)
    assert all((c.page_start, c.page_end) == (5, 5) for c in chunks)
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        first_word = nxt.content.split()[0]
        assert first_word in prev.content.split()[-8:]  # overlap carries the previous tail
    assert chunks[-1].content.split()[-1] == "word199"


def test_oversize_block_flushes_pending_blocks_first() -> None:
    blocks = [Block(1, "S", "short intro."), Block(1, "S", _long_text(120))]
    chunks = _chunk(blocks)
    assert chunks[0].content == "short intro."
    assert len(chunks) > 2


def test_embedding_input_prefix_and_raw_content() -> None:
    (chunk,) = _chunk([Block(1, "4. Access > 4.2 Passwords", "Rotate every 90 days.")], "Policy")
    assert chunk.content == "Rotate every 90 days."
    assert chunk.embedding_input == "Policy > 4. Access > 4.2 Passwords\nRotate every 90 days."


def test_deterministic() -> None:
    blocks = [Block(1, "S", _long_text(150)), Block(2, "T", "tail text here.")]
    assert _chunk(blocks) == _chunk(blocks)


def test_defaults_come_from_settings() -> None:
    chunks = chunk_blocks([Block(1, "S", "hello world")], "Doc")
    assert len(chunks) == 1
    assert chunks[0].token_estimate >= 1


def test_blank_blocks_are_skipped() -> None:
    assert _chunk([Block(1, "S", "   ")]) == []
