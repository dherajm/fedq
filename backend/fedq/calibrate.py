"""Cost-model calibration (docs/03-algorithms.md A5, docs/06 M5).

Measures this machine and the connected sources, then fits the constants of fedq.optimizer.cost
by non-negative least squares:

  source fragment  t = overhead + scan * scanned + row * rows + value * rows * columns   (per kind)
  hash join        t = c_build * build + c_probe * probe + c_out * out
  hash aggregate   t = c_agg * rows + c_group * groups
  filter           t = c_filter * rows

Source fragments run with the network simulator off, so only the source + decode work is
measured; latency and bandwidth come from each source's network settings at planning time.
Writes data/calibration.json: {"constants": ..., "fit": ...}; the planner loads it automatically.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict

from fedq.catalog.store import TableInfo
from fedq.engine import Engine
from fedq.executor import operators as op
from fedq.optimizer.cost import CALIBRATION_PATH, CostConstants, scans_table
from fedq.planner.fragment import Fragment, FragmentTable
from fedq.sql import ir
from fedq.types import DataType


# ------------------------------------------------------------------ least squares
def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting; None if singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def nnls(xs: list[list[float]], ys: list[float], relative: bool = False) -> tuple[list[float], float]:
    """Least squares with every coefficient >= 0 (active-set: drop the most negative
    coefficient and refit until none is negative). Features are scaled to unit maximum
    first so that the normal equations stay well conditioned. With relative=True each sample is
    weighted by 1/y, minimising relative instead of absolute error (timings span 0.3 ms to 500 ms,
    and a plan choice between two small fetches matters as much as one between two large ones).
    Returns (coefficients, unweighted R²)."""
    k = len(xs[0])
    w = [1 / max(y, 0.05) for y in ys] if relative else [1.0] * len(ys)
    scale = [max(abs(x[j]) for x in xs) or 1.0 for j in range(k)]
    xn = [[x[j] / scale[j] * wi for j in range(k)] for x, wi in zip(xs, w)]
    yw = [y * wi for y, wi in zip(ys, w)]
    active = list(range(k))
    coef = [0.0] * k
    while active:
        ata = [[sum(x[i] * x[j] for x in xn) for j in active] for i in active]
        aty = [sum(x[i] * y for x, y in zip(xn, yw)) for i in active]
        sol = _solve(ata, aty)
        if sol is None:  # collinear: drop the last feature and retry
            active.pop()
            continue
        if min(sol) >= 0:
            coef = [0.0] * k
            for i, v in zip(active, sol):
                coef[i] = v / scale[i]
            break
        active.pop(sol.index(min(sol)))
    pred = [sum(c * xj for c, xj in zip(coef, x)) for x in xs]
    mean = statistics.fmean(ys)
    ss_tot = sum((y - mean) ** 2 for y in ys) or 1e-12
    ss_res = sum((y - p) ** 2 for y, p in zip(ys, pred))
    return coef, 1 - ss_res / ss_tot


def _time(fn: Callable[[], object], reps: int) -> float:
    """Median wall time in ms over `reps` runs, after one warm-up run."""
    fn()
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000)
    return statistics.median(out)


# ------------------------------------------------------------------ sources
def _ranged(t: TableInfo, indexed: bool):
    """A numeric or date column with min/max statistics, either a leading index column or not."""
    leading = {ix["columns"][0] for ix in t.indexes if ix.get("columns")}
    cols = [c for c in t.visible_columns
            if c.type in (DataType.INT, DataType.FLOAT, DataType.DATE) and (c.name in leading) == indexed
            and c.stats and c.stats.get("min") is not None and c.stats.get("max") is not None]
    cols.sort(key=lambda c: (not c.name.endswith("_id"), c.type != DataType.INT, c.name))
    return cols[0] if cols else None


def _cut(col, frac: float):
    """Literal at fraction `frac` of the column's [min, max] range."""
    lo, hi = col.stats["min"], col.stats["max"]
    if col.type == DataType.DATE:
        a, b = dt.date.fromisoformat(str(lo)[:10]), dt.date.fromisoformat(str(hi)[:10])
        return ir.Lit(a + dt.timedelta(days=int(frac * (b - a).days)), DataType.DATE)
    v = float(lo) + frac * (float(hi) - float(lo))
    return ir.Lit(int(v) if col.type == DataType.INT else v, col.type)


def measure_sources(engine: Engine, reps: int, log: Callable[[str], None]) -> dict[str, list[dict]]:
    """Per table: fetches filtered on an indexed column (the source reads ~what it returns), filtered on
    a non-indexed column (it reads everything, returns little) and unfiltered, with 1, half and all
    columns, so that overhead, scan, row and value costs can be told apart."""
    samples: dict[str, list[dict]] = {}
    for t in engine.catalog.list_tables():
        src = engine.catalog.get_source(t.source_name)
        if src is None or not src.enabled:
            continue
        conn = engine.connector(src)
        vis = t.visible_columns
        col_sets = [vis[:1], vis[: max(2, len(vis) // 2)], vis]
        plans: list[list[ir.Expr]] = [[]]
        for indexed, fracs in ((True, (0.0, 0.01, 0.1, 0.4)), (False, (0.01, 0.2))):
            col = _ranged(t, indexed)
            if col is not None:
                c = ir.Col(t.name, col.name, col.type)
                plans += [[ir.Cmp("<=", c, _cut(col, f))] for f in fracs]
        n = 0
        for preds in plans:
            for cols in col_sets:
                frag = Fragment("cal", src, [FragmentTable(t.name, t)],
                                [ir.Col(t.name, c.name, c.type) for c in cols], preds)

                def fetch(f=frag, cn=conn):
                    return sum(len(b) for b in cn.execute(f))

                rows = fetch()
                ms = _time(fetch, reps)
                scanned = float(t.row_count or rows) if scans_table(src.kind, t, t.name, preds) else 0.0
                samples.setdefault(src.kind, []).append(
                    {"table": t.name, "rows": rows, "cols": len(cols), "scanned": scanned, "ms": ms})
                n += 1
        log(f"  {src.kind:8} {t.name:18} {n} fragments measured")
    return samples


MIN_R2 = 0.5


def fit_sources(samples: dict[str, list[dict]]) -> tuple[dict, dict]:
    """Per source kind. Two identifiability rules:
    - if every sample scanned the same number of rows (one file), the scan term and the fixed
      overhead cannot be told apart; file work is parsing, so the scan term takes it (no intercept);
    - if the fit explains little (R² < MIN_R2, e.g. tiny tables where timings are connection
      overhead plus noise), keep the default per-row costs and fit only the overhead."""
    d = CostConstants()
    consts: dict[str, dict] = {"overhead": {}, "scan": {}, "per_row": {}, "per_value": {}}
    fit = {}
    for kind, ss in samples.items():
        ys = [s["ms"] for s in ss]
        names = ["overhead", "scan", "per_row", "per_value"]
        feats = [[1.0, s["scanned"], s["rows"], s["rows"] * s["cols"]] for s in ss]
        note = None
        if len({s["scanned"] for s in ss}) < 2 and ss[0]["scanned"] > 0:
            names, feats = names[1:], [f[1:] for f in feats]
            note = "one file size only: fixed overhead folded into the scan cost"
        coef, r2 = nnls(feats, ys, relative=True)
        values = dict.fromkeys(("overhead", "scan", "per_row", "per_value"), 0.0)
        values.update(zip(names, coef))
        pred = [sum(c * x for c, x in zip(coef, f)) for f in feats]
        rel_err = statistics.fmean(abs(p - y) / max(y, 1e-6) for p, y in zip(pred, ys))
        folded = note is not None
        # with one file size the timings are near-constant and R² only measures noise; judge by error
        if (rel_err > 0.25) if folded else (r2 < MIN_R2):
            values = {n: getattr(d, n).get(kind, 0.0) for n in ("scan", "per_row", "per_value")}
            rest = [y - (values["scan"] * s["scanned"] + s["rows"] * (values["per_row"] + s["cols"] * values["per_value"]))
                    for y, s in zip(ys, ss)]
            values["overhead"] = max(statistics.median(rest), 0.0)
            note = (f"poor fit (R² {r2:.2f}, timings are mostly fixed overhead at this data size): "
                    "default row costs kept, overhead fitted")
        for n, v in values.items():
            consts[n][kind] = v
        fit[kind] = {"samples": len(ss), "r2": round(r2, 4), "mean_rel_error": round(rel_err, 4),
                     "max_ms": round(max(ys), 2),
                     "max_rows": max(s["rows"] for s in ss), "note": note}
    return consts, fit


# ------------------------------------------------------------------ engine operators
class _Static(op.Operator):
    name = "Static"

    def __init__(self, rows: list[tuple], schema: list[ir.Expr]):
        super().__init__([], schema)
        self.rows = rows

    def _run(self):
        for i in range(0, len(self.rows), 2048):
            yield self.rows[i:i + 2048]


def _drain(node: op.Operator) -> int:
    return sum(len(b) for b in node.batches())


def measure_engine(reps: int, log: Callable[[str], None]) -> dict[str, list[dict]]:
    rng = random.Random(42)
    a_k, a_v = ir.Col("a", "k", DataType.INT), ir.Col("a", "v", DataType.FLOAT)
    b_k, b_v = ir.Col("b", "k", DataType.INT), ir.Col("b", "v", DataType.FLOAT)
    joins, aggs, filters = [], [], []

    for build in (1_000, 5_000, 20_000):
        brows = [(i, rng.random()) for i in range(build)]
        for probe in (5_000, 20_000, 80_000):
            for spread in (1, 4):  # probe keys drawn from build * spread values: ~1/spread match
                prows = [(rng.randrange(build * spread), rng.random()) for _ in range(probe)]

                def run(br=brows, pr=prows):
                    return _drain(op.HashJoin(_Static(pr, [a_k, a_v]), _Static(br, [b_k, b_v]), [a_k], [b_k], "right"))

                out = run()
                joins.append({"build": build, "probe": probe, "out": out, "ms": _time(run, reps)})
    log(f"  hash join: {len(joins)} sizes")

    for n in (5_000, 20_000, 80_000):
        for groups in (10, 1_000, n // 2):
            rows = [(rng.randrange(groups), rng.random()) for _ in range(n)]

            def run_agg(r=rows):
                return _drain(op.HashAggregate(_Static(r, [a_k, a_v]), [a_k],
                                               [ir.Agg("sum", a_v), ir.Agg("count", None, type=DataType.INT)]))

            aggs.append({"rows": n, "groups": groups, "ms": _time(run_agg, reps)})

            def run_filter(r=rows):
                return _drain(op.Filter(_Static(r, [a_k, a_v]), ir.Cmp(">", a_v, ir.Lit(0.5, DataType.FLOAT))))

            filters.append({"rows": n, "ms": _time(run_filter, reps)})
    log(f"  aggregate and filter: {len(aggs)} sizes")
    return {"join": joins, "aggregate": aggs, "filter": filters}


def fit_engine(samples: dict[str, list[dict]]) -> tuple[dict, dict]:
    j, a, f = samples["join"], samples["aggregate"], samples["filter"]
    (cb, cp, co), r2j = nnls([[s["build"], s["probe"], s["out"]] for s in j], [s["ms"] for s in j])
    (ca, cg), r2a = nnls([[s["rows"], s["groups"]] for s in a], [s["ms"] for s in a])
    (cf,), r2f = nnls([[s["rows"]] for s in f], [s["ms"] for s in f])
    consts = {"c_build": cb, "c_probe": cp, "c_out": co, "c_agg": ca, "c_group": cg, "c_filter": cf}
    fit = {"hash_join": {"samples": len(j), "r2": round(r2j, 4)},
           "aggregate": {"samples": len(a), "r2": round(r2a, 4)},
           "filter": {"samples": len(f), "r2": round(r2f, 4)}}
    return consts, fit


# ------------------------------------------------------------------ entry point
def calibrate(engine: Engine | None = None, reps: int = 3, write: bool = True,
              log: Callable[[str], None] = print) -> dict:
    engine = engine or Engine()
    k = CostConstants()
    log("measuring engine operators…")
    eng_consts, eng_fit = fit_engine(measure_engine(reps, log))
    log("measuring sources (network simulation off)…")
    src_samples = measure_sources(engine, reps, log)
    src_consts, src_fit = fit_sources(src_samples)
    for name, v in eng_consts.items():
        setattr(k, name, v)
    for name, per_kind in src_consts.items():
        getattr(k, name).update(per_kind)
    k.calibrated = True
    result = {
        "created_at": time.time(),
        "constants": {n: ({kk: round(vv, 8) for kk, vv in v.items()} if isinstance(v, dict) else
                          (round(v, 8) if isinstance(v, float) else v)) for n, v in asdict(k).items()},
        "fit": {"engine": eng_fit, "sources": src_fit},
        "source_samples": src_samples,
    }
    if write:
        CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
        CALIBRATION_PATH.write_text(json.dumps(result, indent=1))
    return result
