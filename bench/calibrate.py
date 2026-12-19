"""Calibrate the cost model on this machine (see fedq/calibrate.py).

Usage (from backend/):  uv run python ../bench/calibrate.py [--reps 3] [--dry-run]
Writes data/calibration.json, which the planner loads at start-up (restart the API afterwards).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fedq.calibrate import calibrate
from fedq.optimizer.cost import CALIBRATION_PATH, CostConstants


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true", help="fit and print, but do not write calibration.json")
    args = ap.parse_args()
    r = calibrate(reps=args.reps, write=not args.dry_run)
    c, d = r["constants"], CostConstants()

    print("\nengine (µs per row)           default   calibrated")
    for name in ("c_build", "c_probe", "c_out", "c_agg", "c_group", "c_filter"):
        print(f"  {name:26} {getattr(d, name) * 1000:9.3f}   {c[name] * 1000:10.3f}")
    print("  fit R²: " + ", ".join(f"{k} {v['r2']:.3f}" for k, v in r["fit"]["engine"].items()))

    print("\nsources      overhead ms   scan µs/row   row µs   value µs   R²     error  samples")
    for kind, f in r["fit"]["sources"].items():
        print(f"  {kind:10} {c['overhead'][kind]:11.3f} {c['scan'][kind] * 1000:13.4f} {c['per_row'][kind] * 1000:8.3f}"
              f" {c['per_value'][kind] * 1000:10.4f}   {f['r2']:.3f}  {f['mean_rel_error'] * 100:4.0f}%  {f['samples']}")
        if f.get("note"):
            print(f"             ↳ {f['note']}")
    print("\n" + ("dry run: nothing written" if args.dry_run else f"wrote {CALIBRATION_PATH}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
