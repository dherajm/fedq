"""Cost-model calibration: own non-negative least squares, index-aware scan rule, constants loading."""

from __future__ import annotations

import json
import random

from fedq.calibrate import nnls
from fedq.catalog.store import ColumnInfo, TableInfo
from fedq.optimizer.cost import CostConstants, load_constants, scans_table
from fedq.sql import ir
from fedq.types import DataType


def test_nnls_recovers_known_coefficients():
    rng = random.Random(1)
    xs = [[1.0, rng.uniform(0, 1e5), rng.uniform(0, 5e4)] for _ in range(60)]
    ys = [2.0 + 3e-4 * a + 7e-4 * b + rng.gauss(0, 0.05) for _, a, b in xs]
    (c0, c1, c2), r2 = nnls(xs, ys)
    assert abs(c0 - 2.0) < 0.1 and abs(c1 - 3e-4) < 1e-5 and abs(c2 - 7e-4) < 1e-5
    assert r2 > 0.999


def test_nnls_never_returns_negative_coefficients():
    xs = [[1.0, float(i)] for i in range(1, 30)]
    ys = [10.0 - 0.1 * i for i in range(1, 30)]  # true slope is negative
    coef, _ = nnls(xs, ys)
    assert min(coef) >= 0 and coef[1] == 0


def test_relative_weighting_fits_small_values():
    xs = [[1.0, float(n)] for n in (10, 100, 1_000, 10_000, 100_000)]
    ys = [0.3 + 2e-3 * x[1] for x in xs]
    ys[-1] *= 1.3  # one large, noisy sample
    (c0, _), _ = nnls(xs, ys, relative=True)
    assert abs(c0 - 0.3) < 0.05  # absolute least squares would let the outlier inflate the intercept


def test_scan_rule_uses_leading_index_columns():
    t = TableInfo("orders", "orders", [ColumnInfo("order_id", "order_id", DataType.INT),
                                       ColumnInfo("status", "status", DataType.TEXT)],
                  indexes=[{"columns": ["order_id"], "unique": True}])
    by_id = ir.Cmp("<=", ir.Col("o", "order_id", DataType.INT), ir.Lit(5, DataType.INT))
    by_status = ir.Cmp("=", ir.Col("o", "status"), ir.Lit("Open", DataType.TEXT))
    assert not scans_table("postgres", t, "o", [by_id])
    assert scans_table("postgres", t, "o", [by_status])
    assert scans_table("postgres", t, "o", [])
    assert not scans_table("mongodb", t, "o", [], extra_indexed_col="order_id")  # semi-join key list
    assert scans_table("csv", t, "o", [by_id])  # files have no indexes


def test_load_constants_merges_partial_files(tmp_path):
    p = tmp_path / "calibration.json"
    p.write_text(json.dumps({"constants": {"c_build": 0.001, "overhead": {"postgres": 0.2}, "bogus": 1}}))
    k = load_constants(p)
    assert k.c_build == 0.001 and k.overhead["postgres"] == 0.2
    assert k.overhead["mongodb"] == CostConstants().overhead["mongodb"]  # unspecified kinds keep defaults
