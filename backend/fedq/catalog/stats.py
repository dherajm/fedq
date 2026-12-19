"""ANALYZE: collect table and column statistics (docs/03-algorithms.md A8).

Per table: row count, average row width. Per column: NDV, null fraction,
min / max, and an equi-depth histogram (B buckets, B+1 boundaries, each bucket
holding ~1/B of the non-null values) for numeric and date columns, and a
most-common-values list (MCV, as in PostgreSQL): every value when a column has at
most MCV_ALL distinct values, otherwise up to MCV_MAX values that are clearly more
frequent than average. The optimiser uses MCVs for equality selectivity; the
English-to-SQL assistant shows them to the model so it spells values correctly.

Statistics are computed by FedQ from one full scan through the connector, so the same code
works for every source type. Row count, null counts and min / max are exact. Tables larger than
SAMPLE_ROWS are summarised from a uniform reservoir sample (algorithms/reservoir.py): histograms,
MCV fractions and widths come from the sample, and the number of distinct values is estimated
with the Haas-Stokes "Duj1" estimator, as PostgreSQL does:

    D = n·d / (n − f1 + f1·n / N)

n = sampled non-null values, d = distinct among them, f1 = values seen exactly once in the sample,
N = non-null values in the table. A column whose sample is all-distinct is taken to be unique.
"""

from __future__ import annotations

import datetime as dt
import time
from collections import Counter

from fedq.algorithms.reservoir import Reservoir
from fedq.catalog.store import Catalog, TableInfo
from fedq.connectors.base import Connector
from fedq.planner.fragment import Fragment, FragmentTable
from fedq.sql import ir
from fedq.types import DataType, row_bytes

BUCKETS = 20
SAMPLE_ROWS = 100_000
MCV_ALL = 200
MCV_MAX = 10


def equi_depth(sorted_values: list, buckets: int = BUCKETS) -> list:
    n = len(sorted_values)
    if n == 0:
        return []
    b = min(buckets, n)
    return [sorted_values[min(round(i * (n - 1) / b), n - 1)] for i in range(b + 1)]


def duj1(sample_values: list, total_non_null: int) -> float:
    """Distinct-value estimate from a sample (Haas & Stokes 1998, as in PostgreSQL's ANALYZE)."""
    n = len(sample_values)
    if n == 0:
        return 0.0
    counts = Counter(sample_values)
    d = len(counts)
    if n >= total_non_null:
        return float(d)
    f1 = sum(1 for c in counts.values() if c == 1)
    if f1 == n:  # every sampled value distinct: assume unique
        return float(total_non_null)
    est = n * d / (n - f1 + f1 * n / total_non_null)
    return float(min(max(est, d), total_non_null))


def most_common(non_null: list, rows: int) -> list | None:
    """[[value, fraction of all rows], ...], most frequent first, or None if nothing stands out."""
    if not non_null or rows == 0:
        return None
    counts = Counter(non_null)
    if len(counts) <= MCV_ALL:
        top = counts.most_common()
    else:
        avg = len(non_null) / len(counts)
        top = [(v, n) for v, n in counts.most_common(MCV_MAX) if n >= 1.25 * avg]
    return [[_jsonable(v), n / rows] for v, n in top] or None


def _jsonable(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


def analyze_table(catalog: Catalog, conn: Connector, table: TableInfo, sample_rows: int = SAMPLE_ROWS) -> dict:
    t0 = time.perf_counter()
    cols = table.visible_columns
    frag = Fragment("analyze", conn.source, [FragmentTable("t", table)], [ir.Col("t", c.name, c.type)
                                                                          for c in cols])
    sample: Reservoir[tuple] = Reservoir(sample_rows, seed=len(table.name))
    k = len(cols)
    nulls = [0] * k
    lo: list = [None] * k
    hi: list = [None] * k
    sortable = [c.type not in (DataType.JSON, DataType.BOOL) for c in cols]
    for batch in conn.execute(frag):
        sample.extend(batch)
        for i in range(k):
            vals = [r[i] for r in batch if r[i] is not None]
            nulls[i] += len(batch) - len(vals)
            if vals and sortable[i]:
                try:
                    bmin, bmax = min(vals), max(vals)
                except TypeError:  # mixed types (schemaless sources)
                    sortable[i] = False
                    continue
                if lo[i] is None or bmin < lo[i]:
                    lo[i] = bmin
                if hi[i] is None or bmax > hi[i]:
                    hi[i] = bmax
    rows = sample.seen
    srows = sample.items
    n_s = len(srows)
    total_bytes_sample = sum(row_bytes(r) for r in srows)
    col_stats = {}
    for i, c in enumerate(cols):
        non_null = [r[i] for r in srows if r[i] is not None]
        nn_total = rows - nulls[i]
        try:
            ndv = duj1(non_null, nn_total)
        except TypeError:  # unhashable values
            ndv = float(len(non_null))
        s = {"ndv": round(ndv), "null_frac": nulls[i] / rows if rows else 0.0,
             "min": None, "max": None, "histogram": None, "mcv": None}
        if c.type not in (DataType.JSON, DataType.FLOAT):
            try:
                s["mcv"] = most_common(non_null, n_s)
            except TypeError:
                pass
        if non_null and sortable[i]:
            s["min"], s["max"] = _jsonable(lo[i]), _jsonable(hi[i])
            if c.type.numeric or c.type.temporal:
                try:
                    hist = equi_depth(sorted(non_null))
                    hist[0], hist[-1] = lo[i], hi[i]  # exact ends even when sampled
                    s["histogram"] = [_jsonable(v) for v in hist]
                except TypeError:
                    pass
        col_stats[c.id] = s
    catalog.save_stats(table.id, rows, total_bytes_sample / n_s if n_s else 0.0, col_stats)
    return {"table": table.name, "rows": rows, "columns": len(cols), "sampled": not sample.complete,
            "sample_rows": n_s, "time_ms": round((time.perf_counter() - t0) * 1000, 1)}
