import datetime as dt

import pytest

from fedq.catalog.store import Catalog, ColumnInfo, TableInfo
from fedq.sql import ir
from fedq.sql.binder import Binder, QueryError
from fedq.types import DataType as T


@pytest.fixture
def catalog():
    cat = Catalog(":memory:")
    pg = cat.add_source("pg", "postgres", {"dsn": "x"})
    mg = cat.add_source("mg", "mongodb", {"database": "x"})
    other = cat.add_source("other", "mongodb", {"database": "y"})
    cat.replace_tables(pg.id, [TableInfo("customers", "customers", [
        ColumnInfo("customer_id", "customer_id", T.INT), ColumnInfo("name", "name", T.TEXT),
        ColumnInfo("city", "city", T.TEXT)], row_count=100)])
    cat.replace_tables(mg.id, [TableInfo("orders", "orders", [
        ColumnInfo("order_id", "order_id", T.TEXT), ColumnInfo("customer_id", "customer_id", T.INT),
        ColumnInfo("amount", "amount", T.FLOAT), ColumnInfo("placed", "placed", T.DATE)], row_count=1000)])
    cat.replace_tables(other.id, [TableInfo("dup", "dup", [ColumnInfo("a", "a", T.INT)])])
    cat.replace_tables(pg.id, cat.list_tables(pg.id) + [TableInfo("dup", "dup", [ColumnInfo("a", "a", T.INT)])])
    return cat


def bind(cat, sql):
    return Binder(cat).bind(sql)


def test_brief_example(catalog):
    bq = bind(catalog, """SELECT c.name, SUM(o.amount) AS total_purchase FROM customers c
                          JOIN orders o ON c.customer_id = o.customer_id
                          WHERE c.city = 'Bengaluru' GROUP BY c.name""")
    assert [t.source.name for t in bq.tables] == ["pg", "mg"]
    assert [str(p) for p in bq.local_preds["c"]] == ["c.city = 'Bengaluru'"]
    assert len(bq.join_edges) == 1 and bq.grouped
    assert [n for n, _ in bq.select] == ["name", "total_purchase"]
    assert {c.name for c in bq.needed["o"]} == {"customer_id", "amount"}


@pytest.mark.parametrize("sql,fragment", [
    ("SELEC * FROM customers", "syntax"),
    ("SELECT * FROM custmers", "did you mean 'customers'"),
    ("SELECT nme FROM customers", "did you mean 'name'"),
    ("SELECT customer_id FROM customers c, orders o", "ambiguous"),
    ("SELECT * FROM dup", "more than one source"),
    ("SELECT name, COUNT(*) FROM customers", "GROUP BY"),
    ("SELECT * FROM customers WHERE name > 3", "cannot compare"),
    ("SELECT * FROM customers c LEFT JOIN orders o ON c.customer_id = o.customer_id", "not supported"),
    ("SELECT * FROM customers WHERE customer_id IN (SELECT customer_id FROM orders)", "not supported"),
    ("SELECT SUM(name) FROM customers", "needs numbers"),
])
def test_errors(catalog, sql, fragment):
    with pytest.raises(QueryError) as e:
        bind(catalog, sql)
    assert fragment in e.value.message or fragment == e.value.kind


def test_qualified_source_resolves_duplicate(catalog):
    bq = bind(catalog, "SELECT a FROM other.dup")
    assert bq.tables[0].source.name == "other"


def test_dates_intervals_and_folding(catalog):
    bq = bind(catalog, "SELECT order_id FROM orders WHERE placed < DATE '1995-01-31' + INTERVAL '1' MONTH "
                       "AND amount <= 1 + 10")
    preds = bq.local_preds["orders"]
    assert ir.Lit(dt.date(1995, 2, 28), T.DATE) in [p.right for p in preds]
    assert ir.Lit(11, T.INT) in [p.right for p in preds]


def test_or_factoring_recovers_join_and_pushable_filters(catalog):
    bq = bind(catalog, """SELECT name FROM customers c, orders o
        WHERE (c.customer_id = o.customer_id AND c.city = 'A' AND o.amount > 5)
           OR (c.customer_id = o.customer_id AND c.city = 'B' AND o.amount < 2)""")
    assert len(bq.join_edges) == 1
    assert len(bq.local_preds["c"]) == 1 and isinstance(bq.local_preds["c"][0], ir.Or)
    assert len(bq.local_preds["o"]) == 1
    assert len(bq.residual_preds) == 1


def test_order_by_alias_position_and_hidden(catalog):
    bq = bind(catalog, "SELECT name AS n, city FROM customers ORDER BY n DESC, 2, customer_id")
    assert bq.order_by == [(0, True), (1, False), (2, False)]
    assert len(bq.order_extra) == 1


def test_group_by_select_alias(catalog):
    bq = bind(catalog, "SELECT EXTRACT(YEAR FROM placed) AS y, COUNT(*) FROM orders GROUP BY y ORDER BY y")
    assert bq.group_keys == [ir.Func("extract_year", (ir.Col("orders", "placed"),))]
