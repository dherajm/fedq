"""Cardinality (row count) estimation from catalogue statistics.

Rules (docs/02-system-design.md §2.6):
  col = const         1 / NDV                (histogram-free; falls back to 0.1)
  range               histogram fraction, else (hi - lo) / (max - min), else 1/3
  IN (k values)       k / NDV
  LIKE                0.1 (prefix) / 0.05 (contains)
  IS NULL             null_frac
  AND                 product (independence), OR: s1 + s2 - s1*s2
  R ⋈ S on a = b      |R| * |S| / max(NDV(a), NDV(b))
"""

from __future__ import annotations

import bisect
import datetime as dt
from functools import lru_cache

from fedq.sql import ir
from fedq.sql.binder import BoundQuery

DEFAULT_EQ = 0.1
DEFAULT_RANGE = 1 / 3
DEFAULT_LIKE = 0.1


def _num(v):
    """Map a value to a number for range interpolation."""
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dt.datetime):
        return v.timestamp() / 86400
    if isinstance(v, dt.date):
        return float(v.toordinal())
    if isinstance(v, str):
        try:
            return float(dt.date.fromisoformat(v[:10]).toordinal())
        except ValueError:
            return None
    return None


class Estimator:
    def __init__(self, bq: BoundQuery):
        self.bq = bq
        self.tables = {t.alias: t.table for t in bq.tables}
        self._join_size = lru_cache(maxsize=None)(self._join_size_impl)

    # --- statistics access ---
    def table_rows(self, alias: str) -> float:
        return float(max(self.tables[alias].row_count or 1000, 1))

    def stats(self, col: ir.Col) -> dict | None:
        info = self.tables[col.alias].column(col.name)
        return info.stats if info else None

    def is_unique(self, col: ir.Col) -> bool:
        return any(ix["unique"] and ix["columns"] == [col.name] for ix in self.tables[col.alias].indexes)

    def ndv(self, col: ir.Col) -> float:
        s = self.stats(col)
        if s and s.get("ndv"):
            return float(s["ndv"])
        rows = self.table_rows(col.alias)
        if self.is_unique(col):
            return rows
        return max(rows / 10, 1.0)

    # --- selectivity ---
    def eq_selectivity(self, col: ir.Col, value) -> float:
        """Fraction of rows with col = value. Uses the MCV list when there is one (exact for listed
        values; the remaining rows are spread evenly over the remaining distinct values)."""
        st = self.stats(col)
        if not st and not self.is_unique(col):
            return DEFAULT_EQ
        mcv = (st or {}).get("mcv")
        if mcv:
            key = value.isoformat() if hasattr(value, "isoformat") else value
            for v, f in mcv:
                if v == key:
                    return f
            rest = 1.0 - sum(f for _, f in mcv) - (st.get("null_frac") or 0.0)
            others = self.ndv(col) - len(mcv)
            return max(rest, 0.0) / others if others > 0 else 0.0
        return 1.0 / self.ndv(col)

    def selectivity(self, e: ir.Expr) -> float:
        if isinstance(e, ir.And):
            s = 1.0
            for a in e.args:
                s *= self.selectivity(a)
            return s
        if isinstance(e, ir.Or):
            s = 0.0
            for a in e.args:
                x = self.selectivity(a)
                s = s + x - s * x
            return s
        if isinstance(e, ir.Not):
            return 1.0 - self.selectivity(e.arg)
        if isinstance(e, ir.Cmp):
            left, right, op = e.left, e.right, e.op
            if isinstance(left, ir.Lit) and isinstance(right, ir.Col):
                left, right, op = right, left, ir.FLIP[op]
            if isinstance(left, ir.Col) and isinstance(right, ir.Lit):
                if op == "=":
                    return self.eq_selectivity(left, right.value)
                if op == "<>":
                    return 1.0 - self.eq_selectivity(left, right.value)
                return self._range(left, op, right.value)
            if op == "=":
                return DEFAULT_EQ
            return DEFAULT_RANGE
        if isinstance(e, ir.InList):
            if isinstance(e.arg, ir.Col):
                s = min(1.0, sum(self.eq_selectivity(e.arg, v.value) for v in e.values))
            else:
                s = min(1.0, DEFAULT_EQ * len(e.values))
            return 1.0 - s if e.negated else s
        if isinstance(e, ir.Like):
            s = DEFAULT_LIKE if not e.pattern.startswith("%") else DEFAULT_LIKE / 2
            if "%" not in e.pattern and "_" not in e.pattern and isinstance(e.arg, ir.Col):
                s = 1.0 / self.ndv(e.arg)
            return 1.0 - s if e.negated else s
        if isinstance(e, ir.IsNull):
            s = 0.05
            if isinstance(e.arg, ir.Col) and (st := self.stats(e.arg)) and st.get("null_frac") is not None:
                s = st["null_frac"]
            return 1.0 - s if e.negated else s
        if isinstance(e, ir.Lit):
            return 1.0 if e.value is True else 0.0
        return DEFAULT_RANGE

    def _range(self, col: ir.Col, op: str, value) -> float:
        st = self.stats(col)
        v = _num(value)
        if not st or v is None:
            return DEFAULT_RANGE
        hist = st.get("histogram")
        if hist and len(hist) >= 2:
            bounds = [_num(b) for b in hist]
            if None not in bounds:
                return self._hist_fraction(bounds, v, op)
        lo, hi = _num(st.get("min")), _num(st.get("max"))
        if lo is None or hi is None or hi <= lo:
            return DEFAULT_RANGE
        frac = min(max((v - lo) / (hi - lo), 0.0), 1.0)
        return frac if op in ("<", "<=") else 1.0 - frac

    @staticmethod
    def _hist_fraction(bounds: list[float], v: float, op: str) -> float:
        """Equi-depth histogram: B buckets between B+1 boundaries, each holding 1/B of the rows."""
        nb = len(bounds) - 1
        if v <= bounds[0]:
            below = 0.0
        elif v >= bounds[-1]:
            below = 1.0
        else:
            i = bisect.bisect_right(bounds, v) - 1
            width = bounds[i + 1] - bounds[i]
            inside = (v - bounds[i]) / width if width > 0 else 0.5
            below = (i + inside) / nb
        return below if op in ("<", "<=") else 1.0 - below

    # --- sizes ---
    def base_rows(self, alias: str) -> float:
        s = 1.0
        for p in self.bq.local_preds.get(alias, []):
            s *= self.selectivity(p)
        return max(self.table_rows(alias) * s, 1.0)

    def column_ndv_after_filter(self, col: ir.Col) -> float:
        return max(min(self.ndv(col), self.base_rows(col.alias)), 1.0)

    def join_size(self, aliases: frozenset[str]) -> float:
        return self._join_size(aliases)

    def _join_size_impl(self, aliases: frozenset[str]) -> float:
        size = 1.0
        for a in aliases:
            size *= self.base_rows(a)
        # each pair of joined tables divides by the larger NDV of its join key; several edges
        # between the same pair form one composite key, whose NDV is the product of the
        # column NDVs capped by the (filtered) table size
        pairs: dict[frozenset, list] = {}
        for e in self.bq.join_edges:
            if e.left.alias in aliases and e.right.alias in aliases:
                pairs.setdefault(frozenset((e.left.alias, e.right.alias)), []).append(e)
        for edges in pairs.values():
            sides: dict[str, list[ir.Col]] = {}
            for e in edges:
                for c in (e.left, e.right):
                    sides.setdefault(c.alias, []).append(c)
            ndvs = []
            for alias, cols in sides.items():
                prod = 1.0
                for c in cols:
                    prod *= self.column_ndv_after_filter(c)
                ndvs.append(min(prod, self.base_rows(alias)))
            size /= max(ndvs)
        for p in self.bq.residual_preds:
            if p.aliases() <= aliases:
                size *= self.selectivity(p)
        return max(size, 1.0)
