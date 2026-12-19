"""Cost model. Units are estimated milliseconds.

  fragment at source s  = overhead_k + latency_s + bytes / bandwidth_s
                          + scanned * scan_k + rows * row_k + rows * columns * value_k
  hash join             = c_build * |build| + c_probe * |probe| + c_out * |out|
  aggregate             = c_agg * |input| + c_group * |groups|
  filter                = c_filter * |input|

k is the source kind. `scanned` is the rows the source has to read: the whole table for CSV / XML
(they have no indexes) and for a fetch without pushed predicates; otherwise the estimated output.
When a source has no simulated network settings, planning still assumes a nominal network
(PLANNING_LATENCY_MS, PLANNING_BANDWIDTH) so that moving fewer bytes is always preferred.
The constants below are defaults; bench/calibrate.py measures them on this machine and writes
data/calibration.json, which load_constants() picks up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path

from fedq.catalog.store import SourceInfo, TableInfo
from fedq.sql import ir
from fedq.types import DataType

PLANNING_LATENCY_MS = 1.0
PLANNING_BANDWIDTH_MBPS = 100.0

TYPE_WIDTH = {DataType.INT: 8, DataType.FLOAT: 8, DataType.DATE: 4, DataType.TIMESTAMP: 8, DataType.BOOL: 1,
              DataType.TEXT: 24, DataType.JSON: 64, DataType.NULL: 1}


CALIBRATION_PATH = Path(__file__).resolve().parents[3] / "data" / "calibration.json"
SOURCE_KINDS = ("postgres", "mongodb", "csv", "xml")


@dataclass
class CostConstants:
    # engine CPU (ms per row)
    c_build: float = 0.0006
    c_probe: float = 0.0003
    c_out: float = 0.0004
    c_filter: float = 0.0002
    c_agg: float = 0.0006
    c_group: float = 0.001
    # source costs by kind: fixed per fragment (ms), per row read, per row returned, per value decoded
    overhead: dict = field(default_factory=lambda: {"postgres": 3.0, "mongodb": 1.0, "csv": 0.5, "xml": 0.5})
    scan: dict = field(default_factory=lambda: {"postgres": 0.0, "mongodb": 0.0005, "csv": 0.002, "xml": 0.006})
    per_row: dict = field(default_factory=lambda: {"postgres": 0.0006, "mongodb": 0.002, "csv": 0.0005, "xml": 0.0005})
    per_value: dict = field(default_factory=lambda: {"postgres": 0.0001, "mongodb": 0.0004, "csv": 0.0001, "xml": 0.0001})
    calibrated: bool = False

    def per_row_ms(self, kind: str) -> float:
        return self.per_row.get(kind, 0.002)


def load_constants(path: Path | None = None) -> CostConstants:
    path = path or CALIBRATION_PATH
    k = CostConstants()
    if path.exists():
        try:
            data = json.loads(path.read_text()).get("constants", {})
        except (OSError, ValueError, AttributeError):
            return k
        for f in fields(CostConstants):
            if f.name in data:
                v = data[f.name]
                setattr(k, f.name, {**getattr(k, f.name), **v} if isinstance(v, dict) else v)
    return k


FILE_KINDS = {"csv", "xml"}  # no indexes: every fetch reads the whole file


def _indexed_column(e: ir.Expr, alias: str, leading: set[str]) -> bool:
    """Is e a sargable predicate (col op literal, col IN (...)) on a leading index column?"""
    if isinstance(e, ir.And):
        return any(_indexed_column(a, alias, leading) for a in e.args)
    if isinstance(e, ir.Cmp) and e.op in ("=", "<", "<=", ">", ">="):
        col, other = (e.left, e.right) if isinstance(e.left, ir.Col) else (e.right, e.left)
        return isinstance(col, ir.Col) and isinstance(other, ir.Lit) and col.alias == alias and col.name in leading
    if isinstance(e, ir.InList) and not e.negated:
        return isinstance(e.arg, ir.Col) and e.arg.alias == alias and e.arg.name in leading
    return False


def scans_table(kind: str, table: TableInfo, alias: str, preds: list[ir.Expr],
                extra_indexed_col: str | None = None) -> bool:
    """Does a fetch of this table read every row? Yes for files, and for databases unless a pushed
    predicate (or a semi-join key list on `extra_indexed_col`) can use the leading column of an index."""
    if kind in FILE_KINDS:
        return True
    leading = {ix["columns"][0] for ix in table.indexes if ix.get("columns")}
    if extra_indexed_col is not None and extra_indexed_col in leading:
        return False
    return not any(_indexed_column(p, alias, leading) for p in preds)


class CostModel:
    def __init__(self, constants: CostConstants | None = None):
        self.k = constants or load_constants()

    @staticmethod
    def width(cols: list[ir.Col], stats_lookup=None) -> float:
        w = 0.0
        for c in cols:
            w += TYPE_WIDTH.get(c.type, 16) + 1
        return max(w, 4.0)

    def network(self, source: SourceInfo, nbytes: float) -> float:
        latency = source.latency_ms if source.latency_ms > 0 else PLANNING_LATENCY_MS
        bw = source.bandwidth_mbps if source.bandwidth_mbps > 0 else PLANNING_BANDWIDTH_MBPS
        return latency + nbytes / (bw * 1000)  # MB/s -> bytes per ms

    def source_work(self, kind: str, rows: float, ncols: int, scanned: float = 0.0) -> float:
        k = self.k
        return (k.overhead.get(kind, 1.0) + scanned * k.scan.get(kind, 0.0)
                + rows * (k.per_row.get(kind, 0.002) + ncols * k.per_value.get(kind, 0.0002)))

    def fragment(self, source: SourceInfo, rows: float, width: float, ncols: int = 1,
                 scanned: float = 0.0) -> float:
        return self.network(source, rows * width) + self.source_work(source.kind, rows, ncols, scanned)

    def hash_join(self, build_rows: float, probe_rows: float, out_rows: float) -> float:
        return self.k.c_build * build_rows + self.k.c_probe * probe_rows + self.k.c_out * out_rows

    def aggregate(self, rows: float, groups: float = 1.0) -> float:
        return self.k.c_agg * rows + self.k.c_group * groups
