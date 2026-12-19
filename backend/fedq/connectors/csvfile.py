"""CSV connector: a folder of .csv files with a header row, one table per file."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path

from fedq.catalog.store import ColumnInfo, TableInfo
from fedq.connectors.base import ConnectorError
from fedq.connectors.filebased import SAMPLE_ROWS, FileConnector, infer_type, sql_name

# kept importable from here for older code and tests
__all__ = ["CsvConnector", "infer_type"]


class CsvConnector(FileConnector):
    kind = "csv"
    extension = ".csv"
    format_label = "CSV"

    def discover(self) -> list[TableInfo]:
        self.test()
        out = []
        for f in self.files():
            with open(f, newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None)
                if not header:
                    continue
                sample = []
                rows = 0
                for row in reader:
                    if rows < SAMPLE_ROWS:
                        sample.append(row)
                    rows += 1
            cols = []
            for i, h in enumerate(header):
                values = [r[i] for r in sample if i < len(r)]
                cols.append(ColumnInfo(name=sql_name(h, i), native_path=h, type=infer_type(values),
                                       nullable=any(v == "" for v in values)))
            out.append(TableInfo(name=f.stem.lower(), native_name=f.name, columns=cols, row_count=rows,
                                 avg_row_bytes=f.stat().st_size / max(rows, 1)))
        return out

    def raw_rows(self, path: Path, table: TableInfo, native_paths: list[str]) -> Iterator[list[str | None]]:
        with open(path, newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            pos = {h: i for i, h in enumerate(header)}
            try:
                idx = [pos[p] for p in native_paths]
            except KeyError as e:
                raise ConnectorError(f"{path.name}: column {e} no longer exists — rediscover the schema") from e
            for raw in reader:
                yield [raw[i] if i < len(raw) else None for i in idx]
