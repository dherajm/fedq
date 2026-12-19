"""Correctness oracle: DuckDB holding all TPC-H tables, running the original SQL.

DuckDB is never used to answer FedQ queries — only to check them.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
from pathlib import Path

import duckdb

from fedq.datasets import oracle_path

REL_TOL = 1e-6
ABS_TOL = 1e-6


def oracle_available() -> bool:
    return oracle_path().exists()


def oracle_rows(sql: str, path: Path | None = None) -> list[tuple]:
    """Runs on the active dataset's oracle (fedq.datasets)."""
    con = duckdb.connect(str(path or oracle_path()), read_only=True)
    try:
        rows = con.execute(sql).fetchall()
    finally:
        con.close()
    return [tuple(_norm(v) for v in r) for r in rows]


def _norm(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, dt.datetime) and v.time() == dt.time():
        return v.date()
    return v


def _close(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(float(a), float(b), rel_tol=REL_TOL, abs_tol=ABS_TOL)
    return a == b


def _sort_key(row: tuple):
    out = []
    for v in row:
        if v is None:
            out.append((0, ""))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append((1, round(float(v), 4)))
        else:
            out.append((2, str(v)))
    return out


def compare(expected: list[tuple], actual: list[tuple], ordered: bool = False) -> tuple[bool, str]:
    """Multiset equality with float tolerance; if ordered, also row-by-row in order."""
    if len(expected) != len(actual):
        return False, f"row count differs: expected {len(expected)}, got {len(actual)}"
    if expected and len(expected[0]) != len(actual[0]):
        return False, f"column count differs: expected {len(expected[0])}, got {len(actual[0])}"
    if ordered:
        for i, (e, a) in enumerate(zip(expected, actual)):
            if not all(_close(x, y) for x, y in zip(e, a)):
                break
        else:
            return True, "match (in order)"
        # fall through: maybe only ties are ordered differently
    es, as_ = sorted(expected, key=_sort_key), sorted(actual, key=_sort_key)
    for i, (e, a) in enumerate(zip(es, as_)):
        if not all(_close(x, y) for x, y in zip(e, a)):
            return False, f"row differs: expected {e}, got {a}"
    if ordered:
        return True, "match (same rows; tied rows in a different order)"
    return True, "match"
