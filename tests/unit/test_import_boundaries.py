from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

APP_DIR = Path(__file__).resolve().parent.parent.parent / "app"
SYNC_PACKAGES = ("worker", "ingestion")


def _violations(path: Path) -> list[str]:
    found: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "asyncpg" or alias.name == "app.db.session_async":
                    found.append(f"{path.name}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = {a.name for a in node.names}
            if module.split(".")[0] == "asyncpg" or module == "app.db.session_async":
                found.append(f"{path.name}:{node.lineno} from {module} import ...")
            if module == "app.db" and "session_async" in names:
                found.append(f"{path.name}:{node.lineno} from app.db import session_async")
            if module == "asyncio" and "run" in names:
                found.append(f"{path.name}:{node.lineno} from asyncio import run")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncio"
        ):
            found.append(f"{path.name}:{node.lineno} asyncio.run()")
    return found


def test_sync_packages_have_no_async_db_or_asyncio_run() -> None:
    files = [p for pkg in SYNC_PACKAGES for p in (APP_DIR / pkg).rglob("*.py")]
    assert files, "expected python files under app/worker and app/ingestion"
    violations = [v for f in files for v in _violations(f)]
    assert violations == []


def test_scanner_detects_violations(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import asyncio\nimport asyncpg\nfrom app.db.session_async import get_async_engine\n"
        "asyncio.run(main())\n",
        encoding="utf-8",
    )
    assert len(_violations(bad)) == 3
