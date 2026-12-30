"""Session-scoped fixtures for Tier-1 deterministic evaluation tests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import pytest

from app.retrieval.schemas import RetrievalMode, RetrievalResult
from evals.corpus_harness import (
    DemoCorpusHarness,
    create_demo_corpus_harness,
    load_golden_entries,
)
from evals.schema import GoldenEntry
from evals.validate_golden import REPO_ROOT, load_manifest

THRESHOLDS_PATH = REPO_ROOT / "evals" / "thresholds.json"

EVAL_MODES = (
    RetrievalMode.vector_only,
    RetrievalMode.hybrid,
    RetrievalMode.hybrid_rerank,
)


@pytest.fixture(scope="session")
def demo_corpus_db() -> Iterator[DemoCorpusHarness]:
    """Ingest the 10 demo PDFs into a temporary migrated DB and drop it on teardown."""
    with create_demo_corpus_harness() as harness:
        yield harness


@pytest.fixture(scope="session")
def golden_entries() -> list[GoldenEntry]:
    return load_golden_entries()


@pytest.fixture(scope="session")
def demo_manifest() -> dict[str, Any]:
    return load_manifest()


@pytest.fixture(scope="session")
def thresholds() -> dict[str, Any]:
    """Committed thresholds written by ``python -m evals.calibrate``."""
    data: dict[str, Any] = json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="session")
def eval_routes(
    demo_corpus_db: DemoCorpusHarness,
    golden_entries: list[GoldenEntry],
) -> dict[str, str]:
    """Tool chosen by the real ``route_query`` node (rules + ``MockLLM`` fallback) per row."""

    async def _run() -> dict[str, str]:
        try:
            return {row.query_id: await demo_corpus_db.route(row) for row in golden_entries}
        finally:
            await demo_corpus_db.aclose_loop_engines()

    return asyncio.run(_run())


@pytest.fixture(scope="session")
def eval_results(
    demo_corpus_db: DemoCorpusHarness,
    golden_entries: list[GoldenEntry],
) -> dict[RetrievalMode, dict[str, RetrievalResult]]:
    """Run all 70 golden queries across all 3 retrieval modes once per session."""

    async def _run() -> dict[RetrievalMode, dict[str, RetrievalResult]]:
        out: dict[RetrievalMode, dict[str, RetrievalResult]] = {}
        try:
            for mode in EVAL_MODES:
                mode_res: dict[str, RetrievalResult] = {}
                for row in golden_entries:
                    mode_res[row.query_id] = await demo_corpus_db.retrieve(row, mode)
                out[mode] = mode_res
            return out
        finally:
            await demo_corpus_db.aclose_loop_engines()

    return asyncio.run(_run())
