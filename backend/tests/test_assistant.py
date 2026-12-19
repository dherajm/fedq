"""English-to-SQL assistant: the parts that do not need a model (prompt building, cleaning, checking)."""

from __future__ import annotations

from fedq.catalog.store import Catalog, ColumnInfo, TableInfo
from fedq.nl.assistant import Assistant, clean_sql, join_keys, schema_context, value_matches
from fedq.types import DataType


def catalog(tmp_path) -> Catalog:
    cat = Catalog(tmp_path / "c.db")
    pg = cat.add_source("crm", "postgres", {})
    mg = cat.add_source("shop", "mongodb", {})
    cat.replace_tables(pg.id, [
        TableInfo("customers", "customers", [ColumnInfo("customer_id", "customer_id", DataType.INT),
                                             ColumnInfo("city", "city", DataType.TEXT)]),
        TableInfo("countries", "countries", [ColumnInfo("country_id", "country_id", DataType.INT),
                                             ColumnInfo("name", "name", DataType.TEXT)]),
    ])
    cat.replace_tables(mg.id, [TableInfo("orders", "orders", [
        ColumnInfo("order_id", "order_id", DataType.INT), ColumnInfo("customer_id", "customer_id", DataType.INT),
        ColumnInfo("priority", "priority", DataType.TEXT), ColumnInfo("placed", "placed", DataType.DATE)])])
    tables = {t.name: t for t in cat.list_tables()}
    col = {c.name: c.id for c in tables["orders"].columns}
    cat.save_stats(tables["orders"].id, 4, 40, {
        col["priority"]: {"ndv": 2, "null_frac": 0, "mcv": [["Urgent", 0.5], ["Low", 0.5]]},
        col["placed"]: {"ndv": 4, "null_frac": 0, "min": "2024-01-01", "max": "2024-12-31"},
    })
    ccol = {c.name: c.id for c in tables["customers"].columns}
    cat.save_stats(tables["customers"].id, 3, 20, {
        ccol["city"]: {"ndv": 3, "null_frac": 0, "mcv": [["Bengaluru", 0.4], ["New York", 0.3], ["Chennai", 0.3]]}})
    cat.update_column(col["placed"], description="date the order was placed")
    return cat


def test_join_keys_from_column_names(tmp_path):
    keys = join_keys(catalog(tmp_path).list_tables())
    assert keys == ["orders.customer_id = customers.customer_id"]


def test_schema_context_lists_values_ranges_and_descriptions(tmp_path):
    ctx = schema_context(catalog(tmp_path).list_tables())
    assert "priority text  values: 'Urgent', 'Low'" in ctx
    assert "placed date  from 2024-01-01 to 2024-12-31  -- date the order was placed" in ctx
    assert "TABLE orders  -- MongoDB source shop" in ctx


def test_value_linking_matches_multi_word_values(tmp_path):
    tables = catalog(tmp_path).list_tables()
    hints = value_matches("Urgent orders from customers in new york?", tables)
    assert "'Urgent' is a value of orders.priority" in hints
    assert "'New York' is a value of customers.city" in hints
    assert value_matches("orders per month", tables) == []


def test_clean_sql_strips_fences_thinking_and_extra_statements():
    raw = "<think>hmm</think>Here you go:\n```sql\nSELECT 1 FROM t;\nSELECT 2;\n```\nDone."
    assert clean_sql(raw) == "SELECT 1 FROM t;"
    assert clean_sql("no sql here") == ""


def test_check_uses_the_binder(tmp_path):
    a = Assistant(catalog(tmp_path))
    assert a.check("SELECT priority, COUNT(*) FROM orders GROUP BY priority") is None
    assert "not found" in a.check("SELECT colour FROM orders")
