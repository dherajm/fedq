"""XML connector: a folder of .xml files, one table per file.

Layout expected (the common "record list" shape of data feeds and exports):

    <product_suppliers>                         root element  -> the table
      <offer product_id="1" supplier_id="2">    each child    -> one row
        <stock_qty>3325</stock_qty>             attributes and child elements -> columns
        <terms><currency>USD</currency></terms> nested elements -> flattened (terms_currency)
      </offer>
    </product_suppliers>

Column native paths: "@name" for an attribute, "a/b" for a (nested) child element.
Files are parsed as a stream (iterparse) so memory stays flat, and through defusedxml so
a hostile file cannot expand entities or reach the network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from defusedxml.ElementTree import iterparse

from fedq.catalog.store import ColumnInfo, TableInfo
from fedq.connectors.base import ConnectorError
from fedq.connectors.filebased import SAMPLE_ROWS, FileConnector, infer_type, sql_name

MAX_DEPTH = 3  # row element + up to two levels of nesting below it


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # drop an XML namespace "{uri}"


def _fields(elem, prefix: str = "", depth: int = 1) -> Iterator[tuple[str, str | None]]:
    """(native_path, text) for every attribute and leaf element of a row element."""
    if not prefix:
        for k, v in elem.attrib.items():
            yield "@" + _local(k), v
    for child in elem:
        path = prefix + _local(child.tag)
        if len(child) and depth < MAX_DEPTH:
            yield from _fields(child, path + "/", depth + 1)
        else:
            text = (child.text or "").strip()
            yield path, text if text else None


class XmlConnector(FileConnector):
    kind = "xml"
    extension = ".xml"
    format_label = "XML"

    def _rows(self, path: Path) -> Iterator:
        """Yield each row element once it is fully parsed, then free it."""
        depth = 0
        root = None
        try:
            for event, elem in iterparse(str(path), events=("start", "end"), forbid_dtd=True):
                if event == "start":
                    depth += 1
                    if root is None:
                        root = elem
                    continue
                depth -= 1
                if depth == 1:
                    yield elem
                    root.clear()  # drop rows already handed out
        except Exception as e:  # ParseError, defusedxml's DTDForbidden / EntitiesForbidden
            raise ConnectorError(f"{path.name}: not a readable XML file ({e})") from e

    def discover(self) -> list[TableInfo]:
        self.test()
        out = []
        for f in self.files():
            order: dict[str, list[str | None]] = {}
            rows = 0
            for elem in self._rows(f):
                if rows < SAMPLE_ROWS:
                    seen = set()
                    for path, text in _fields(elem):
                        order.setdefault(path, [None] * rows).append(text)
                        seen.add(path)
                    for path, vals in order.items():
                        if path not in seen:
                            vals.append(None)
                rows += 1
            if not order:
                continue
            cols = []
            for i, (path, values) in enumerate(order.items()):
                name = sql_name(path.lstrip("@").replace("/", "_"), i)
                cols.append(ColumnInfo(name=name, native_path=path, type=infer_type(values),
                                       nullable=any(v is None for v in values)))
            out.append(TableInfo(name=f.stem.lower(), native_name=f.name, columns=cols, row_count=rows,
                                 avg_row_bytes=f.stat().st_size / max(rows, 1)))
        return out

    def raw_rows(self, path: Path, table: TableInfo, native_paths: list[str]) -> Iterator[list[str | None]]:
        getters = []
        for p in native_paths:
            if p.startswith("@"):
                getters.append(lambda e, a=p[1:]: e.get(a))
            else:
                def child(e, q=p):
                    t = e.findtext(q)
                    return t.strip() if t is not None and t.strip() else None
                getters.append(child)
        for elem in self._rows(path):
            yield [g(elem) for g in getters]
