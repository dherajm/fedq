"""Integration: every workload query, every strategy, must equal the DuckDB oracle.

Needs PostgreSQL, MongoDB and the demo data (bench/load_data.py --sf 0.01). Skipped otherwise.
"""

from pathlib import Path

import pytest
from conftest import TEST_DATASET, TEST_ORACLE

from fedq.catalog.store import Catalog
from fedq.engine import Engine, RunOptions
from fedq.planner.planner import STRATEGIES

WORKLOAD = Path(__file__).resolve().parents[2] / "bench" / "workload"
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    from fedq.demo import register_demo
    if not TEST_ORACLE.exists():
        pytest.skip("demo data not loaded")
    eng = Engine(Catalog(tmp_path_factory.mktemp("cat") / "catalog.db"))
    try:
        register_demo(eng, ["ironleaf"], ironleaf=TEST_DATASET)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"sources not reachable: {e}")
    return eng


QUERIES = sorted(WORKLOAD.glob("*.sql"))


@pytest.mark.parametrize("strategy", list(STRATEGIES))
@pytest.mark.parametrize("path", QUERIES, ids=[p.stem for p in QUERIES])
def test_matches_oracle(engine, path, strategy):
    from fedq.oracle import compare, oracle_rows

    sql = path.read_text()
    result = engine.run(sql, strategy, RunOptions(network=False), log=False)
    ok, msg = compare(oracle_rows(sql, TEST_ORACLE), result.rows, ordered="order by" in sql.lower())
    assert ok, msg


@pytest.mark.parametrize("algorithm", ["dp_left", "dp_bushy", "greedy_card", "goo", "written"])
def test_every_join_order_gives_same_answer(engine, algorithm):
    from fedq.oracle import compare, oracle_rows

    sql = (WORKLOAD / "q08.sql").read_text()
    result = engine.run(sql, "optimized", RunOptions(network=False, join_algorithm=algorithm), log=False)
    ok, msg = compare(oracle_rows(sql, TEST_ORACLE), result.rows, ordered=True)
    assert ok, msg
