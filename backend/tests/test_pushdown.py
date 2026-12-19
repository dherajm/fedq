"""Aggregate pushdown and semi-join reduction.

Unit: Bloom filter properties. Integration (needs PostgreSQL / MongoDB): SQL NULL semantics of
pushed aggregates on purpose-built data, and pushed plans agreeing with engine-only plans.
"""

from __future__ import annotations

import datetime as dt
import random

import pytest
from conftest import TEST_DATASET, TEST_ORACLE

from fedq.algorithms.bloom import BloomFilter
from fedq.catalog.store import Catalog, ColumnInfo, SourceInfo, TableInfo
from fedq.engine import Engine, RunOptions
from fedq.oracle import compare
from fedq.types import DataType


# ---------------------------------------------------------------- Bloom filter
def test_bloom_has_no_false_negatives_and_bounded_false_positives():
    rng = random.Random(7)
    keys = rng.sample(range(10_000_000), 5_000)
    bf = BloomFilter.for_capacity(len(keys), 0.01)
    for k in keys:
        bf.add(k)
    assert all(k in bf for k in keys)
    others = [x for x in rng.sample(range(10_000_000, 20_000_000), 20_000)]
    fp = sum(x in bf for x in others) / len(others)
    assert fp < 0.02  # target 1 %
    assert abs(bf.expected_fp_rate() - 0.01) < 0.005


def test_bloom_treats_equal_sql_values_alike():
    bf = BloomFilter.for_capacity(10)
    bf.add(3)
    bf.add("abc")
    bf.add(dt.date(2024, 1, 2))
    assert 3.0 in bf and "abc" in bf and dt.date(2024, 1, 2) in bf
    assert BloomFilter.for_capacity(1000, 0.01).size_bytes < 1300  # ~9.6 bits per key


# ---------------------------------------------------------------- NULL semantics, MongoDB
MONGO_DOCS = [
    {"g": "a", "x": 1, "s": "pear", "d": dt.datetime(2024, 5, 1)},
    {"g": "a", "x": None, "s": "Apple", "d": dt.datetime(2023, 1, 1)},
    {"g": "a", "s": None},  # x missing entirely
    {"g": "b", "x": None},
    {"g": "b"},
    {"x": 5},  # g missing -> NULL group
    {"g": None, "x": 7},
]


@pytest.fixture(scope="module")
def mongo_engine(tmp_path_factory):
    pymongo = pytest.importorskip("pymongo")
    client = pymongo.MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=1500)
    try:
        client.admin.command("ping")
    except Exception:  # noqa: BLE001
        pytest.skip("MongoDB not running")
    db = client["fedq_test_nulls"]
    db.drop_collection("t")
    db["t"].insert_many([dict(d) for d in MONGO_DOCS])
    cat = Catalog(tmp_path_factory.mktemp("cat") / "c.db")
    src = cat.add_source("m", "mongodb", {"uri": "mongodb://localhost:27017", "database": "fedq_test_nulls"})
    cat.replace_tables(src.id, [TableInfo("t", "t", [
        ColumnInfo("g", "g", DataType.TEXT), ColumnInfo("x", "x", DataType.INT),
        ColumnInfo("s", "s", DataType.TEXT), ColumnInfo("d", "d", DataType.DATE)])])
    yield Engine(cat)
    client.drop_database("fedq_test_nulls")


def _both(engine: Engine, sql: str):
    on = engine.run(sql, "optimized", RunOptions(network=False), log=False)
    off = engine.run(sql, "optimized", RunOptions(network=False, aggregate_pushdown=False), log=False)
    return on, off


@pytest.mark.integration
@pytest.mark.parametrize("sql", [
    "SELECT g, COUNT(*), COUNT(x), SUM(x), AVG(x), MIN(x), MAX(x) FROM t GROUP BY g",
    "SELECT COUNT(*), COUNT(x), SUM(x), MIN(s), MAX(s) FROM t WHERE x > 100",  # no rows at all
    "SELECT MIN(s), MAX(s), MIN(d), MAX(d) FROM t",
    "SELECT EXTRACT(YEAR FROM d) AS y, COUNT(*) FROM t GROUP BY y",
    "SELECT g, SUM(x * 2 - 1) FROM t GROUP BY g HAVING COUNT(*) > 1",
])
def test_mongo_pushed_aggregates_follow_sql_null_rules(mongo_engine, sql):
    on, off = _both(mongo_engine, sql)
    assert on.plan["fragments"][0]["details"].get("group_by") is not None, "expected the GROUP BY to be pushed"
    ok, msg = compare(off.rows, on.rows, ordered=False)
    assert ok, msg


@pytest.mark.integration
def test_mongo_sum_of_only_nulls_is_null(mongo_engine):
    on, _ = _both(mongo_engine, "SELECT g, SUM(x) FROM t WHERE g = 'b' GROUP BY g")
    assert on.rows == [("b", None)]


# ---------------------------------------------------------------- whole workload, ablations
@pytest.fixture(scope="module")
def demo_engine(tmp_path_factory):
    from fedq.catalog.stats import analyze_table
    from fedq.demo import register_demo
    if not TEST_ORACLE.exists():
        pytest.skip("demo data not loaded")
    eng = Engine(Catalog(tmp_path_factory.mktemp("cat") / "catalog.db"))
    try:
        register_demo(eng, ["ironleaf"], ironleaf=TEST_DATASET)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"sources not reachable: {e}")
    for t in eng.catalog.list_tables():  # statistics drive the semi-join decisions
        src = eng.catalog.get_source(t.source_name)
        analyze_table(eng.catalog, eng.connector(src), t)
    return eng


@pytest.mark.integration
@pytest.mark.parametrize("sql", [
    "SELECT segment, MIN(name), MAX(city), COUNT(DISTINCT city), SUM(customer_id) FROM customers GROUP BY segment",
    "SELECT category, AVG(list_price), COUNT(*) FROM products GROUP BY category",
    "SELECT supplier_id, SUM(stock_qty) FROM product_suppliers GROUP BY supplier_id HAVING SUM(stock_qty) > 400000",
    "SELECT ship_mode, SUM(CASE WHEN discount > 0.05 THEN 1 ELSE 0 END) FROM order_items GROUP BY ship_mode",
])
def test_pushed_group_by_matches_oracle(demo_engine, sql):
    from fedq.oracle import oracle_rows

    r = demo_engine.run(sql, "optimized", RunOptions(network=False), log=False)
    ok, msg = compare(oracle_rows(sql, TEST_ORACLE), r.rows, ordered=False)
    assert ok, msg


@pytest.mark.integration
def test_semijoins_are_chosen_and_reduce_transfer(demo_engine):
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[2] / "bench" / "workload" / "q03.sql").read_text()
    on = demo_engine.run(sql, "optimized", RunOptions(network=False), log=False)
    off = demo_engine.run(sql, "optimized", RunOptions(network=False, semijoin=False), log=False)
    assert on.plan["semijoins"], "expected at least one semi-join in Q3"
    assert on.metrics["rows_transferred"] < off.metrics["rows_transferred"] / 2
    assert compare(off.rows, on.rows, ordered=True)[0]


def test_bloom_semijoin_in_file_connector(tmp_path):
    (tmp_path / "t.csv").write_text("k,v\n" + "".join(f"{i},{i * 10}\n" for i in range(1, 2001)))
    from fedq.connectors.csvfile import CsvConnector
    from fedq.planner.fragment import Fragment, FragmentTable
    from fedq.sql import ir

    conn = CsvConnector(SourceInfo(1, "f", "csv", {"path": str(tmp_path)}, True, 0, 0, 0))
    [t] = conn.discover()
    bf = BloomFilter.for_capacity(100, 0.01)
    wanted = set(range(1, 2001, 20))
    for k in wanted:
        bf.add(k)
    k = ir.Col("t", "k", DataType.INT)
    frag = Fragment("f1", conn.source, [FragmentTable("t", t)], [k], semijoin=(k, bf))
    got = {r[0] for b in conn.execute(frag) for r in b}
    assert wanted <= got  # no false negatives
    assert len(got - wanted) < 60  # a few false positives at most (~1 % of 1,900)
