"""Value types shared by every layer of the engine."""

from __future__ import annotations

import datetime as dt
from enum import Enum


class DataType(str, Enum):
    INT = "int"
    FLOAT = "float"
    TEXT = "text"
    DATE = "date"
    TIMESTAMP = "timestamp"
    BOOL = "bool"
    JSON = "json"  # arrays / unmapped nested values from MongoDB
    NULL = "null"  # type of a bare NULL literal

    @property
    def numeric(self) -> bool:
        return self in (DataType.INT, DataType.FLOAT)

    @property
    def temporal(self) -> bool:
        return self in (DataType.DATE, DataType.TIMESTAMP)


def comparable(a: DataType, b: DataType) -> bool:
    if DataType.NULL in (a, b) or a == b:
        return True
    if a.numeric and b.numeric:
        return True
    if a.temporal and b.temporal:
        return True
    return False


def type_of_value(v) -> DataType:
    if v is None:
        return DataType.NULL
    if isinstance(v, bool):
        return DataType.BOOL
    if isinstance(v, int):
        return DataType.INT
    if isinstance(v, float):
        return DataType.FLOAT
    if isinstance(v, dt.datetime):
        return DataType.TIMESTAMP
    if isinstance(v, dt.date):
        return DataType.DATE
    if isinstance(v, str):
        return DataType.TEXT
    return DataType.JSON


def value_bytes(v) -> int:
    """Size of a value in FedQ's compact wire format.

    Every connector and every strategy is measured with this same function, so
    "bytes transferred" is comparable across sources even though their real
    protocols differ.
    """
    if v is None:
        return 1
    if isinstance(v, bool):
        return 1
    if isinstance(v, (int, float)):
        return 8
    if isinstance(v, str):
        return 4 + len(v.encode("utf-8"))
    if isinstance(v, dt.datetime):
        return 8
    if isinstance(v, dt.date):
        return 4
    return 4 + len(str(v).encode("utf-8"))


def row_bytes(row: tuple) -> int:
    return sum(value_bytes(v) for v in row)
