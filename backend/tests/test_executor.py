import datetime as dt

from hypothesis import given, settings
from hypothesis import strategies as st

from fedq.executor import operators as op
from fedq.sql import ir
from fedq.sql.evaluate import compile_predicate
from fedq.types import DataType

INT = DataType.INT


class Rows(op.Operator):
    name = "Rows"

    def __init__(self, rows, schema):
        super().__init__([], schema)
        self.rows = rows

    def _run(self):
        yield from op._chunks(self.rows)


def collect(node):
    return [r for b in node.batches() for r in b]


keys = st.one_of(st.none(), st.integers(0, 6))


@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(keys, st.integers()), max_size=40), st.lists(st.tuples(keys, st.integers()), max_size=40),
       st.sampled_from(["left", "right"]))
def test_hash_join_equals_nested_loop(left, right, build):
    a, b = ir.Col("l", "k", INT), ir.Col("r", "k", INT)
    ls = [a, ir.Col("l", "v", INT)]
    rs = [b, ir.Col("r", "v", INT)]
    j = op.HashJoin(Rows(left, ls), Rows(right, rs), [a], [b], build)
    expected = [x + y for x in left for y in right if x[0] is not None and x[0] == y[0]]
    assert sorted(collect(j), key=repr) == sorted(expected, key=repr)


@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(st.integers(0, 3), st.one_of(st.none(), st.integers(-50, 50))), max_size=60))
def test_hash_aggregate(rows):
    g, v = ir.Col("t", "g", INT), ir.Col("t", "v", INT)
    aggs = [ir.Agg("count", None, False, INT), ir.Agg("count", v, False, INT), ir.Agg("sum", v, False, INT),
            ir.Agg("min", v, False, INT), ir.Agg("max", v, False, INT), ir.Agg("count", v, True, INT)]
    out = collect(op.HashAggregate(Rows(rows, [g, v]), [g], aggs))
    for row in out:
        vals = [r[1] for r in rows if r[0] == row[0]]
        nn = [x for x in vals if x is not None]
        assert row[1:] == (len(vals), len(nn), sum(nn) if nn else None, min(nn, default=None),
                           max(nn, default=None), len(set(nn)))
    assert len(out) == len({r[0] for r in rows})


def test_global_aggregate_on_empty_input():
    v = ir.Col("t", "v", INT)
    out = collect(op.HashAggregate(Rows([], [v]), [], [ir.Agg("count", None), ir.Agg("sum", v)]))
    assert out == [(0, None)]


def test_sort_nulls_like_postgres():
    c = ir.Col("t", "x", INT)
    rows = [(3,), (None,), (1,), (2,)]
    assert collect(op.Sort(Rows(rows, [c]), [(0, False)], ["x"])) == [(1,), (2,), (3,), (None,)]
    assert collect(op.Sort(Rows(rows, [c]), [(0, True)], ["x"])) == [(None,), (3,), (2,), (1,)]


def test_three_valued_logic():
    x = ir.Col("t", "x", INT)
    gt = ir.Cmp(">", x, ir.Lit(1, INT))
    schema = [x]
    keep = compile_predicate(ir.Or((gt, ir.IsNull(x))), schema)
    assert [keep(r) for r in [(0,), (2,), (None,)]] == [False, True, True]
    not_gt = compile_predicate(ir.Not(gt), schema)
    assert not_gt((None,)) is False  # NOT unknown is unknown → filtered out
    not_in = compile_predicate(ir.InList(x, (ir.Lit(1, INT), ir.Lit(None, DataType.NULL)), True), schema)
    assert not_in((5,)) is False  # x NOT IN (1, NULL) is never true


def test_date_compares_with_timestamp():
    d = ir.Col("t", "d", DataType.DATE)
    pred = compile_predicate(ir.Cmp("<", d, ir.Lit(dt.date(1995, 3, 15), DataType.DATE)), [d])
    assert pred((dt.date(1995, 3, 14),)) and not pred((dt.date(1995, 3, 15),))


def test_limit_stops_early():
    c = ir.Col("t", "x", INT)
    assert collect(op.Limit(Rows([(i,) for i in range(5000)], [c]), 3)) == [(0,), (1,), (2,)]
