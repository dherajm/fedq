"""XML connector: discovery (attributes, nested elements, missing fields), filtered reads, safety."""

from __future__ import annotations

import pytest

from fedq.catalog.store import SourceInfo
from fedq.connectors.base import ConnectorError
from fedq.connectors.xmlfile import XmlConnector
from fedq.planner.fragment import Fragment, FragmentTable
from fedq.sql import ir
from fedq.types import DataType

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<price_list>
  <offer sku="A-1" supplier_id="7"><price>12.50</price><terms><currency>EUR</currency></terms>
    <valid_from>2025-01-01</valid_from></offer>
  <offer sku="B-2" supplier_id="9"><price>8</price><terms><currency>USD</currency></terms></offer>
  <offer sku="C-3" supplier_id="7"><price>30.25</price><valid_from>2025-06-01</valid_from></offer>
</price_list>
"""


def connector(tmp_path) -> XmlConnector:
    (tmp_path / "price_list.xml").write_text(FEED)
    return XmlConnector(SourceInfo(1, "feeds", "xml", {"path": str(tmp_path)}, True, 0, 0, 0))


def test_discover_columns_and_types(tmp_path):
    [t] = connector(tmp_path).discover()
    assert t.name == "price_list" and t.row_count == 3
    cols = {c.name: (c.native_path, c.type, c.nullable) for c in t.columns}
    assert cols["sku"] == ("@sku", DataType.TEXT, False)
    assert cols["supplier_id"] == ("@supplier_id", DataType.INT, False)
    assert cols["price"][1] == DataType.FLOAT
    assert cols["terms_currency"] == ("terms/currency", DataType.TEXT, True)
    assert cols["valid_from"] == ("valid_from", DataType.DATE, True)


def _fragment(conn, table, cols, preds, semijoin=None):
    return Fragment(id="f1", source=conn.source, tables=[FragmentTable("p", table)],
                    columns=[ir.Col("p", c) for c in cols], predicates=preds, semijoin=semijoin)


def test_execute_filters_and_projects(tmp_path):
    conn = connector(tmp_path)
    [t] = conn.discover()
    pred = ir.Cmp(">", ir.Col("p", "price", DataType.FLOAT), ir.Lit(10, DataType.INT))
    rows = [r for b in conn.execute(_fragment(conn, t, ["sku", "terms_currency"], [pred])) for r in b]
    assert rows == [("A-1", "EUR"), ("C-3", None)]


def test_semijoin_and_preview(tmp_path):
    conn = connector(tmp_path)
    [t] = conn.discover()
    frag = _fragment(conn, t, ["sku"], [], semijoin=(ir.Col("p", "supplier_id"), [9]))
    assert [r for b in conn.execute(frag) for r in b] == [("B-2",)]
    assert len(conn.preview(t, limit=2)) == 2


def test_rejects_entity_expansion(tmp_path):
    (tmp_path / "evil.xml").write_text(
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><r><x><v>&b;</v></x></r>')
    conn = XmlConnector(SourceInfo(1, "feeds", "xml", {"path": str(tmp_path)}, True, 0, 0, 0))
    with pytest.raises(ConnectorError, match="not a readable XML"):
        conn.discover()
