from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from app.retrieval.repository import ChunkRepository

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent.parent
SCANNED_DIRS = ("app", "scripts")
ALLOWED = {
    "app/retrieval/sql.py",
    "app/retrieval/repository.py",
    "app/ingestion/pipeline.py",  # chunk writes during ingestion
    "app/agent/tools/metadata_tool.py",  # read-only stats (P2-T06)
    "scripts/reembed.py",
    # Deviation (documented in plan 03 handoff): reads only `DISTINCT embedding_model`
    # for the startup consistency check; never content, tenant or ACL data.
    "app/providers/startup_checks.py",
}
CHUNKS_READ = re.compile(r"\b(?:FROM|JOIN)\s+chunks\b", re.IGNORECASE)


def _offenders(files: list[Path]) -> list[str]:
    found: list[str] = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if rel in ALLOWED:
            continue
        if CHUNKS_READ.search(path.read_text(encoding="utf-8")):
            found.append(rel)
    return found


def test_only_allowlisted_modules_read_chunks() -> None:
    files = [p for d in SCANNED_DIRS for p in (ROOT / d).rglob("*.py")]
    assert any(p.name == "repository.py" for p in files)
    assert _offenders(files) == []


def test_scanner_detects_an_offending_module(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text('q = "select * from  Chunks c join chunks x"', encoding="utf-8")
    ok = tmp_path / "ok.py"
    ok.write_text('q = "select * from documents"', encoding="utf-8")
    assert CHUNKS_READ.search(bad.read_text(encoding="utf-8"))
    assert not CHUNKS_READ.search(ok.read_text(encoding="utf-8"))


def test_chunk_repository_search_has_no_tenant_or_roles_parameter() -> None:
    params = inspect.signature(ChunkRepository.search).parameters
    assert list(params) == ["self", "mode_sql", "qvec", "tsq", "cand_k", "top_n"]
    for name in params:
        assert "tenant" not in name.lower()
        assert "role" not in name.lower()
    init_params = inspect.signature(ChunkRepository.__init__).parameters
    assert not [n for n in init_params if "tenant" in n.lower() or "role" in n.lower()]


def test_agent_tools_take_no_tenant_or_roles_parameter() -> None:
    from app.agent.tools.metadata_tool import tenant_stats
    from app.agent.tools.rag_tool import hybrid_rag_retrieval
    from app.agent.tools.ticket_tool import finalize_ticket, propose_ticket

    for fn in (tenant_stats, hybrid_rag_retrieval, propose_ticket, finalize_ticket):
        for name in inspect.signature(fn).parameters:
            assert "tenant" not in name.lower()
            assert "role" not in name.lower()
