"""Summarize Locust ``*_stats.csv`` files into a Markdown table.

Usage:
    python scripts/summarize_locust.py evals/reports/load/s0_stats.csv \
        evals/reports/load/s1_stats.csv [--append docs/benchmarks.md]

Cache hit % comes from the custom ``cache_hit`` / ``cache_miss`` rows written by
``loadtests/locustfile.py``; it is ``n/a`` when a CSV has no such rows (e.g. live chat runs).
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path

HEADER = "| Scenario | RPS | Failures % | P50 ms | P95 ms | P99 ms | Cache Hit % |"
SEPARATOR = "|---|---|---|---|---|---|---|"


@dataclass(frozen=True)
class ScenarioRow:
    scenario: str
    rps: float
    failures_pct: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    cache_hit_pct: float | None


def _num(row: dict[str, str], key: str) -> float:
    value = (row.get(key) or "").strip()
    try:
        return float(value)
    except ValueError:
        return 0.0


def parse_stats(path: Path) -> ScenarioRow:
    scenario = path.stem.removesuffix("_stats")
    aggregated: dict[str, str] | None = None
    hits = misses = 0
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            name = (row.get("Name") or "").strip()
            if name == "Aggregated":
                aggregated = row
            elif name == "cache_hit":
                hits += int(_num(row, "Request Count"))
            elif name == "cache_miss":
                misses += int(_num(row, "Request Count"))
    if aggregated is None:
        raise ValueError(f"{path}: no 'Aggregated' row found")
    requests = _num(aggregated, "Request Count")
    failures_pct = _num(aggregated, "Failure Count") / requests * 100.0 if requests else 0.0
    lookups = hits + misses
    return ScenarioRow(
        scenario=scenario,
        rps=_num(aggregated, "Requests/s"),
        failures_pct=failures_pct,
        p50_ms=_num(aggregated, "50%"),
        p95_ms=_num(aggregated, "95%"),
        p99_ms=_num(aggregated, "99%"),
        cache_hit_pct=hits / lookups * 100.0 if lookups else None,
    )


def render_table(rows: list[ScenarioRow]) -> str:
    lines = [HEADER, SEPARATOR]
    for r in rows:
        cache = "n/a" if r.cache_hit_pct is None else f"{r.cache_hit_pct:.1f}"
        lines.append(
            f"| {r.scenario} | {r.rps:.2f} | {r.failures_pct:.2f} | {r.p50_ms:.0f} | "
            f"{r.p95_ms:.0f} | {r.p99_ms:.0f} | {cache} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stats", nargs="+", type=Path, help="Locust *_stats.csv files")
    parser.add_argument("--append", type=Path, default=None, help="append the table to this file")
    args = parser.parse_args(argv)

    table = render_table([parse_stats(p) for p in args.stats])
    print(table)
    if args.append is not None:
        with args.append.open("a", encoding="utf-8") as fh:
            fh.write(f"\n{table}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
