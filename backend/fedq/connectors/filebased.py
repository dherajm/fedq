"""Shared machinery for file sources (CSV, XML): a folder of files, one table per file.

Files cannot run queries, so the wrapper filters and projects rows while reading them.
Only the surviving rows and columns are handed to the engine — "transferred" — which
models a file share with a thin agent next to it. Subclasses only say how to list the
files, infer their columns, and stream raw string values out of them.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

from fedq.algorithms.bloom import BloomFilter
from fedq.catalog.store import TableInfo
from fedq.connectors.base import Batch, Connector, ConnectorError, NativeQuery
from fedq.executor import operators as op
from fedq.planner.fragment import Fragment
from fedq.sql import ir
from fedq.sql.evaluate import compile_predicate
from fedq.types import DataType

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
SAMPLE_ROWS = 1000


def infer_type(values: list[str | None]) -> DataType:
    vals = [v for v in values if v not in (None, "")]
    if not vals:
        return DataType.TEXT
    if all(INT_RE.match(v) for v in vals):
        return DataType.INT
    if all(FLOAT_RE.match(v) for v in vals):
        return DataType.FLOAT
    if all(DATE_RE.match(v) for v in vals):
        return DataType.DATE
    if all(TS_RE.match(v) for v in vals):
        return DataType.TIMESTAMP
    if all(v.lower() in ("true", "false") for v in vals):
        return DataType.BOOL
    return DataType.TEXT


def parser_for(t: DataType):
    if t == DataType.INT:
        return int
    if t == DataType.FLOAT:
        return float
    if t == DataType.DATE:
        return dt.date.fromisoformat
    if t == DataType.TIMESTAMP:
        return dt.datetime.fromisoformat
    if t == DataType.BOOL:
        return lambda s: s.lower() == "true"
    return str


def sql_name(raw: str, i: int) -> str:
    return re.sub(r"[^a-z0-9_]", "_", raw.strip().lower()) or f"col{i}"


class FileConnector(Connector):
    extension = ""        # ".csv"
    format_label = ""     # "CSV"

    @property
    def folder(self) -> Path:
        return Path(os.path.expanduser(self.source.config["path"]))

    def files(self) -> list[Path]:
        return sorted(self.folder.glob(f"*{self.extension}"))

    def raw_rows(self, path: Path, table: TableInfo, native_paths: list[str]) -> Iterator[list[str | None]]:
        """Yield, for every row of the file, the raw text of each requested column (None if missing)."""
        raise NotImplementedError

    def capabilities(self) -> dict[str, str]:
        return {
            "projection": "connector", "filter": "connector", "filter_like": "connector",
            "filter_column_compare": "connector", "filter_arithmetic": "connector", "join": "none",
            "aggregate": "connector", "order_limit": "none", "semijoin": "connector", "indexes": "none",
        }

    def can_aggregate(self, frag: Fragment, keys: list[ir.Expr], aggs: list[ir.Agg]) -> bool:
        return len(frag.tables) == 1  # the wrapper runs FedQ's own hash aggregation next to the file

    def accepts_bloom(self) -> bool:
        return True

    def test(self) -> dict:
        t0 = time.perf_counter()
        if not self.folder.is_dir():
            raise ConnectorError(f"{self.format_label} source '{self.source.name}': folder {self.folder} does not exist")
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                "version": f"{self.format_label} folder", "database": str(self.folder), "files": len(self.files())}

    def can_push(self, pred: ir.Expr, frag: Fragment) -> bool:
        return True  # the wrapper can evaluate any expression while reading

    def translate(self, frag: Fragment) -> NativeQuery:
        t = frag.tables[0]
        cols = ", ".join(c.name for c in frag.columns) or "(none)"
        lines = [f"scan file {t.table.native_name}", f"  keep columns: {cols}"]
        if frag.predicates:
            lines.append("  filter while reading: " + " AND ".join(map(str, frag.predicates)))
        if frag.semijoin is not None:
            col, keys = frag.semijoin
            if isinstance(keys, BloomFilter):
                lines.append(f"  keep only rows whose {col} passes a Bloom filter of {len(keys)} join keys "
                             f"({keys.size_bytes:,} bytes, ~{keys.expected_fp_rate() * 100:.1f}% false positives)")
            else:
                lines.append(f"  keep only {col} in {len(keys)} join keys")
        if frag.aggregated:
            keys = ", ".join(map(str, frag.group_keys)) or "(all rows)"
            lines.append(f"  aggregate while reading: group by {keys}; "
                         + ", ".join(map(str, frag.aggregates)))
        return NativeQuery(self.kind, "\n".join(lines), None)

    def _path(self, table: TableInfo) -> Path:
        path = self.folder / table.native_name
        if not path.exists():
            raise ConnectorError(f"{self.format_label} source '{self.source.name}': {path.name} not found")
        return path

    def execute(self, frag: Fragment, batch_size: int = 2048) -> Iterator[Batch]:
        if not frag.aggregated:
            yield from self._scan(frag, batch_size)
            return
        rows = _Rows(self._scan(frag, batch_size), list(frag.columns))
        yield from op.HashAggregate(rows, frag.group_keys, frag.aggregates).batches()

    def _scan(self, frag: Fragment, batch_size: int) -> Iterator[Batch]:
        if len(frag.tables) != 1:
            raise ConnectorError(f"{self.format_label} fragments cover exactly one file")
        table = frag.tables[0].table
        path = self._path(table)

        # only parse the columns that are needed (output + predicates + semi-join)
        needed: list[ir.Col] = list(dict.fromkeys(
            frag.columns + [c for p in frag.predicates for c in p.columns()]
            + ([frag.semijoin[0]] if frag.semijoin else [])))
        infos = [table.column(c.name) for c in needed]
        parsers = [parser_for(i.type) for i in infos]
        keep = compile_predicate(ir.make_and(frag.predicates), needed)
        out_idx = [needed.index(c) for c in frag.columns]
        sj = None
        if frag.semijoin is not None:
            keys = frag.semijoin[1]
            sj = (needed.index(frag.semijoin[0]), keys if isinstance(keys, BloomFilter) else set(keys))

        batch: Batch = []
        for n, raw in enumerate(self.raw_rows(path, table, [i.native_path for i in infos]), start=1):
            try:
                row = tuple(None if v is None or v == "" else p(v) for v, p in zip(raw, parsers))
            except ValueError as e:
                raise ConnectorError(f"{path.name}: bad value in row {n}: {e}") from e
            if not keep(row):
                continue
            if sj is not None and row[sj[0]] not in sj[1]:
                continue
            batch.append(tuple(row[i] for i in out_idx))
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    def preview(self, table: TableInfo, limit: int = 50) -> list[tuple]:
        cols = table.visible_columns
        parsers = [parser_for(c.type) for c in cols]
        out = []
        for raw in self.raw_rows(self._path(table), table, [c.native_path for c in cols]):
            if len(out) >= limit:
                break
            out.append(tuple(None if v is None or v == "" else p(v) for v, p in zip(raw, parsers)))
        return out


class _Rows(op.Operator):
    """Feeds already-filtered file rows into an operator inside the connector."""

    name = "FileScan"

    def __init__(self, batches: Iterator[Batch], schema: list[ir.Expr]):
        super().__init__([], schema)
        self._batches = batches

    def _run(self):
        yield from self._batches
