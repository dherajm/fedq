"""Correctness harness: every workload query × every strategy must match the DuckDB oracle.

Usage (from backend/):  uv run python ../bench/check.py [--queries q03 q05] [--strategies optimized]
Exit code 1 if any result differs.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fedq.engine import Engine, RunOptions
from fedq.oracle import compare, oracle_rows
from fedq.planner.planner import STRATEGIES

WORKLOAD = Path(__file__).resolve().parent / "workload"


def load_workload(names: list[str] | None = None) -> dict[str, str]:
    out = {}
    for f in sorted(WORKLOAD.glob("*.sql")):
        if names and f.stem not in names:
            continue
        out[f.stem] = f.read_text()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", nargs="*")
    ap.add_argument("--strategies", nargs="*", default=list(STRATEGIES))
    ap.add_argument("--no-network", action="store_true")
    args = ap.parse_args()
    engine = Engine()
    failures = 0
    print(f"{'query':6} {'strategy':18} {'ok':4} {'ms':>9} {'rows moved':>11} {'bytes moved':>12}  note")
    for name, sql in load_workload(args.queries).items():
        expected = oracle_rows(sql)
        for strategy in args.strategies:
            try:
                r = engine.run(sql, strategy, RunOptions(network=not args.no_network), log=False)
            except Exception as e:  # noqa: BLE001
                failures += 1
                print(f"{name:6} {strategy:18} FAIL {'':>9} {'':>11} {'':>12}  {type(e).__name__}: {e}")
                continue
            ok, msg = compare(expected, r.rows, ordered="order by" in sql.lower())
            failures += not ok
            m = r.metrics
            print(f"{name:6} {strategy:18} {'ok' if ok else 'FAIL':4} {m['total_ms']:9.1f} "
                  f"{m['rows_transferred']:11,} {m['bytes_transferred']:12,}  {msg if not ok else ''}")
    print("\nall results match the oracle" if not failures else f"\n{failures} mismatches")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
