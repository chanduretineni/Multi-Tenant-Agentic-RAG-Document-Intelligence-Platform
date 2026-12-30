from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals.compare import KEY_METRICS, main


def _overall(**overrides: float | None) -> dict[str, Any]:
    base: dict[str, float | None] = dict.fromkeys(KEY_METRICS, 0.9)
    base.update(overrides)
    return {"overall": base}


def _write(path: Path, modes: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"schema_version": 1, "modes": modes}), encoding="utf-8")
    return path


def test_within_tolerance_exits_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = _write(tmp_path / "base.json", {"hybrid_rerank": _overall()})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall(mrr=0.88, recall_at_5=0.95)})
    assert main([str(base), str(new), "--tolerance", "0.03"]) == 0
    out = capsys.readouterr().out
    assert "recall_at_5" in out and "No regression" in out


def test_regression_beyond_tolerance_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _write(tmp_path / "base.json", {"hybrid_rerank": _overall()})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall(recall_at_5=0.80)})
    assert main([str(base), str(new), "--tolerance", "0.03"]) == 1
    out = capsys.readouterr().out
    assert "REGRESSION" in out and "hybrid_rerank.recall_at_5" in out


def test_missing_mode_is_skipped_with_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _write(tmp_path / "base.json", {"hybrid_rerank": _overall(), "vector_only": _overall()})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall()})
    assert main([str(base), str(new)]) == 0
    assert "mode 'vector_only' is missing from the new report" in capsys.readouterr().err


def test_strict_modes_fails_on_missing_baseline_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _write(tmp_path / "base.json", {"hybrid_rerank": _overall(), "vector_only": _overall()})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall()})
    assert main([str(base), str(new), "--strict-modes"]) == 1
    assert "vector_only" in capsys.readouterr().err
    # A mode only present in the new report is not an error.
    assert main([str(new), str(base), "--strict-modes"]) == 0


def test_no_common_modes_is_an_error(tmp_path: Path) -> None:
    base = _write(tmp_path / "base.json", {"vector_only": _overall()})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall()})
    assert main([str(base), str(new)]) == 2


def test_unmeasured_metric_is_skipped(tmp_path: Path) -> None:
    base = _write(tmp_path / "base.json", {"hybrid_rerank": _overall(faithfulness=None)})
    new = _write(tmp_path / "new.json", {"hybrid_rerank": _overall(faithfulness=0.1)})
    assert main([str(base), str(new)]) == 0
