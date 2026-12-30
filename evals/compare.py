"""Compare two Tier-2 reports and fail on regressions.

Run: ``python -m evals.compare baseline.json new.json --tolerance 0.03 [--strict-modes]``
Exit codes: 0 no regression, 1 regression beyond tolerance (or, with ``--strict-modes``, a
baseline mode missing from the new report), 2 unusable input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

KEY_METRICS = (
    "recall_at_5",
    "mrr",
    "faithfulness",
    "citation_validity",
    "refusal_accuracy",
    "routing_accuracy",
)


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


def compare_reports(
    baseline: dict[str, Any], new: dict[str, Any], tolerance: float
) -> tuple[list[list[str]], list[str], list[str]]:
    """Return ``(table_rows, regressions, warnings)`` over the modes present in both reports."""
    table: list[list[str]] = []
    regressions: list[str] = []
    warnings: list[str] = []
    base_modes: dict[str, Any] = baseline.get("modes", {})
    new_modes: dict[str, Any] = new.get("modes", {})
    for mode in sorted(set(base_modes) | set(new_modes)):
        if mode not in base_modes or mode not in new_modes:
            where = "baseline" if mode not in base_modes else "new report"
            warnings.append(f"mode '{mode}' is missing from the {where}; skipped")
            continue
        for metric in KEY_METRICS:
            old_v = base_modes[mode]["overall"].get(metric)
            new_v = new_modes[mode]["overall"].get(metric)
            if old_v is None or new_v is None:
                table.append([mode, metric, _fmt(old_v), _fmt(new_v), "n/a", "skipped"])
                continue
            delta = new_v - old_v
            regressed = delta < -tolerance - 1e-12
            status = "REGRESSION" if regressed else "ok"
            table.append([mode, metric, _fmt(old_v), _fmt(new_v), f"{delta:+.4f}", status])
            if regressed:
                regressions.append(f"{mode}.{metric}: {old_v:.4f} -> {new_v:.4f} ({delta:+.4f})")
    return table, regressions, warnings


def _print_table(rows: list[list[str]]) -> None:
    header = ["mode", "metric", "baseline", "new", "delta", "status"]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    for r in [header, *rows]:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(r)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.compare", description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--tolerance", type=float, default=0.03)
    parser.add_argument(
        "--strict-modes",
        action="store_true",
        help="exit 1 if a mode present in the baseline is missing from the new report",
    )
    args = parser.parse_args(argv)

    baseline, new = _load(args.baseline), _load(args.new)
    table, regressions, warnings = compare_reports(baseline, new, args.tolerance)
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    if args.strict_modes:
        missing = sorted(set(baseline.get("modes", {})) - set(new.get("modes", {})))
        if missing:
            print(
                f"ERROR: baseline mode(s) missing from the new report: {', '.join(missing)}",
                file=sys.stderr,
            )
            return 1
    if not table:
        print("ERROR: no modes in common between the two reports", file=sys.stderr)
        return 2
    _print_table(table)
    if regressions:
        print(f"\n{len(regressions)} regression(s) beyond tolerance {args.tolerance}:")
        for line in regressions:
            print(f"  - {line}")
        return 1
    print(f"\nNo regression beyond tolerance {args.tolerance}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
