from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import get_settings
from evals.report import SCHEMA_VERSION
from evals.runner import build_parser, run_tier2

pytestmark = pytest.mark.integration


def _eval_db_count() -> int:
    admin = create_engine(make_url(get_settings().DATABASE_URL_SYNC), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            return int(
                conn.execute(
                    text("SELECT count(*) FROM pg_database WHERE datname LIKE 'rag_eval_%'")
                ).scalar_one()
            )
    finally:
        admin.dispose()


async def test_tier2_mock_smoke_writes_reports_and_cleans_up(tmp_path: Path) -> None:
    before = _eval_db_count()
    args = build_parser().parse_args(
        [
            "tier2",
            "--llm",
            "mock",
            "--limit",
            "8",
            "--label",
            "smoke",
            "--no-cache",
            "--output-dir",
            str(tmp_path),
        ]
    )
    json_path, md_path = await run_tier2(args)

    assert json_path.parent == tmp_path and md_path.parent == tmp_path
    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["llm_mode"] == "mock"
    assert set(report["modes"]) == {"vector_only", "hybrid_rerank"}
    assert len(report["rows"]) == 16
    assert [r["query_id"] for r in report["rows"]] == sorted(r["query_id"] for r in report["rows"])
    assert all(r["error"] is None for r in report["rows"])
    assert all(r["acl_violations"] == 0 for r in report["rows"])
    assert "## (a) Before/after" in md_path.read_text(encoding="utf-8")
    assert _eval_db_count() == before  # temp eval DB dropped
