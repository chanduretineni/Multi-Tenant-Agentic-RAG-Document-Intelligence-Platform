from __future__ import annotations

from pathlib import Path

import pytest

from scripts.summarize_locust import main, parse_stats, render_table

pytestmark = pytest.mark.unit

COLUMNS = (
    "Type,Name,Request Count,Failure Count,Median Response Time,Average Response Time,"
    "Min Response Time,Max Response Time,Average Content Size,Requests/s,Failures/s,"
    "50%,66%,75%,80%,90%,95%,98%,99%,99.9%,99.99%,100%"
)


def _row(
    typ: str, name: str, count: int, fails: int, rps: float, p50: int, p95: int, p99: int
) -> str:
    return (
        f"{typ},{name},{count},{fails},{p50},{p50},1,{p99},0,{rps},0,"
        f"{p50},{p50},{p50},{p50},{p95},{p95},{p99},{p99},{p99},{p99},{p99}"
    )


def _write(path: Path, rows: list[str]) -> Path:
    path.write_text("\n".join([COLUMNS, *rows]) + "\n", encoding="utf-8")
    return path


def test_table_with_cache_rows(tmp_path: Path) -> None:
    csv_path = _write(
        tmp_path / "s2_stats.csv",
        [
            _row("POST", "search_hybrid", 1000, 10, 40.0, 12, 30, 50),
            _row("CACHE", "cache_hit", 750, 0, 30.0, 0, 0, 0),
            _row("CACHE", "cache_miss", 250, 0, 10.0, 0, 0, 0),
            _row("", "Aggregated", 1000, 10, 40.0, 12, 30, 50),
        ],
    )
    table = render_table([parse_stats(csv_path)])
    lines = table.splitlines()
    assert lines[0] == "| Scenario | RPS | Failures % | P50 ms | P95 ms | P99 ms | Cache Hit % |"
    assert lines[2] == "| s2 | 40.00 | 1.00 | 12 | 30 | 50 | 75.0 |"


def test_missing_cache_rows_report_na_and_zero_hits_report_zero(tmp_path: Path) -> None:
    no_cache = _write(
        tmp_path / "s0_stats.csv", [_row("", "Aggregated", 200, 0, 5.5, 100, 200, 300)]
    )
    zero_hits = _write(
        tmp_path / "s1_stats.csv",
        [
            _row("CACHE", "cache_miss", 100, 0, 1.0, 0, 0, 0),
            _row("", "Aggregated", 100, 0, 2.0, 7, 9, 11),
        ],
    )
    assert parse_stats(no_cache).cache_hit_pct is None
    assert parse_stats(zero_hits).cache_hit_pct == 0.0
    table = render_table([parse_stats(no_cache), parse_stats(zero_hits)])
    assert "| s0 | 5.50 | 0.00 | 100 | 200 | 300 | n/a |" in table
    assert "| s1 | 2.00 | 0.00 | 7 | 9 | 11 | 0.0 |" in table


def test_empty_aggregated_and_missing_aggregated(tmp_path: Path) -> None:
    empty = _write(tmp_path / "e_stats.csv", [_row("", "Aggregated", 0, 0, 0.0, 0, 0, 0)])
    assert parse_stats(empty).failures_pct == 0.0
    bad = _write(tmp_path / "b_stats.csv", [_row("GET", "x", 1, 0, 1.0, 1, 1, 1)])
    with pytest.raises(ValueError, match="Aggregated"):
        parse_stats(bad)


def test_cli_append(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    csv_path = _write(tmp_path / "s0_stats.csv", [_row("", "Aggregated", 10, 1, 1.0, 5, 6, 7)])
    out = tmp_path / "benchmarks.md"
    out.write_text("# Benchmarks\n", encoding="utf-8")
    assert main([str(csv_path), "--append", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "| s0 | 1.00 | 10.00 | 5 | 6 | 7 | n/a |" in printed
    content = out.read_text(encoding="utf-8")
    assert content.startswith("# Benchmarks\n") and "| s0 |" in content
