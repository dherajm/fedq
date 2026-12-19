"""Benchmark runner (docs/04-evaluation.md): workload × variants × repetitions, checked against the oracle.

Usage (from backend/):
  uv run python ../bench/run.py                                   # 3 strategies, LAN profile, 3 reps
  uv run python ../bench/run.py --profile wan --reps 5
  uv run python ../bench/run.py --variants optimized opt_no_semijoin opt_no_aggregate --queries q03 q05
Results go to bench/results/bench_<timestamp>.json (also browsable in the Benchmark Lab page).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fedq.benchmark import DEFAULT_VARIANTS, NETWORK_PROFILES, VARIANTS, BenchConfig, BenchmarkRun
from fedq.engine import Engine


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return str(n)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", nargs="*")
    ap.add_argument("--variants", nargs="*", default=DEFAULT_VARIANTS, choices=list(VARIANTS))
    ap.add_argument("--profile", default="lan", choices=list(NETWORK_PROFILES))
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--no-oracle", action="store_true")
    ap.add_argument("--dataset", help="switch the active dataset first (e.g. sf0.1, sf0.1-skew3)")
    ap.add_argument("--timeout", type=float, default=120.0, help="per-query time limit in seconds")
    args = ap.parse_args()

    engine = Engine()
    if args.dataset:
        from fedq.demo import use_dataset

        print(f"switching to dataset {args.dataset} (rediscover + ANALYZE)…")
        use_dataset(engine, args.dataset, log=lambda m: None)
    run = BenchmarkRun(engine, BenchConfig(args.queries, args.variants, args.profile, args.reps,
                                             args.warmup, args.timeout, check_oracle=not args.no_oracle))
    print(f"dataset {run.dataset.get('id', '?')} · {run.total} cells · profile {NETWORK_PROFILES[args.profile]['label']} · "
          f"{args.warmup} warm-up + {args.reps} measured runs each\n")
    print(f"{'query':6} {'variant':18} {'ok':4} {'median ms':>10} {'p90 ms':>9} {'rows moved':>11} {'data moved':>11}")

    def show(r: BenchmarkRun):
        c = r.cells[-1]
        if "error" in c:
            print(f"{c['query']:6} {c['variant']:18} ERR  {c['error']}")
            return
        ok = {True: "ok", False: "FAIL", None: "-"}[c["correct"]]
        print(f"{c['query']:6} {c['variant']:18} {ok:4} {c['median_ms']:10.1f} {c['p90_ms']:9.1f} "
              f"{c['rows_transferred']:11,} {fmt_bytes(c['bytes_transferred']):>11}")

    result = run.run(show)
    path = run.save()
    print("\nvariant              correct   total ms   data moved   speed-up vs B1 (geo-mean)   data reduction")
    for vid, s in result["summary"].items():
        sp = f"{s['geomean_speedup']:.2f}x" if s["geomean_speedup"] else "-"
        red = f"{s['geomean_bytes_reduction']:.1f}x" if s["geomean_bytes_reduction"] else "-"
        print(f"{vid:20} {s['correct']:>3}/{s['queries']:<4} {s['total_ms']:10.1f} {fmt_bytes(s['bytes_transferred']):>12}"
              f"   {sp:>24}   {red:>14}")
    print(f"\nsaved {path.relative_to(Path.cwd().parent) if path.is_relative_to(Path.cwd().parent) else path}")
    bad = any(c.get("correct") is False for c in result["cells"])
    return 1 if bad or result["status"] != "done" else 0


if __name__ == "__main__":
    sys.exit(main())
