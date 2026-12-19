"""Connector (wrapper) interface. One implementation per source type.

The optimiser never looks inside a connector: it asks `capabilities()` and
`can_push()` what can run at the source, and `translate()` shows the native
query that will be sent.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass

from fedq.catalog.store import SourceInfo, TableInfo
from fedq.planner.fragment import Fragment
from fedq.sql import ir

Batch = list[tuple]


class ConnectorError(Exception):
    pass


@dataclass
class NativeQuery:
    language: str  # "sql" | "mongodb" | "csv"
    text: str  # human-readable form, shown in EXPLAIN
    payload: object = None  # what is actually executed (params, pipeline, ...)


CAPABILITY_LABELS = {
    "projection": "Return only the needed columns",
    "filter": "Comparisons, AND / OR, IN, BETWEEN, IS NULL",
    "filter_like": "LIKE pattern filters",
    "filter_column_compare": "Compare two columns of the same table (e.g. a < b)",
    "filter_arithmetic": "Arithmetic inside filters",
    "join": "Join two tables of this source in one query",
    "aggregate": "GROUP BY with COUNT / SUM / AVG / MIN / MAX",
    "order_limit": "ORDER BY and LIMIT",
    "semijoin": "Accept a list of join keys to filter on (IN-list)",
    "indexes": "Reports indexes to the catalogue",
}


class Connector(ABC):
    kind: str = ""

    def __init__(self, source: SourceInfo):
        self.source = source

    # Capability levels: "source" = done by the database, "connector" = done by
    # FedQ's wrapper while reading (CSV), "none" = must be done by the engine.
    # ORDER BY / LIMIT pushdown is not implemented (sorting stays in the engine).
    @abstractmethod
    def capabilities(self) -> dict[str, str]: ...

    @abstractmethod
    def test(self) -> dict: ...

    @abstractmethod
    def discover(self) -> list[TableInfo]: ...

    @abstractmethod
    def can_push(self, pred: ir.Expr, frag: Fragment) -> bool: ...

    @abstractmethod
    def translate(self, frag: Fragment) -> NativeQuery: ...

    @abstractmethod
    def execute(self, frag: Fragment, batch_size: int = 2048) -> Iterator[Batch]: ...

    def supports_joins(self) -> bool:
        return self.capabilities().get("join") == "source"

    def can_aggregate(self, frag: Fragment, keys: list[ir.Expr], aggs: list[ir.Agg]) -> bool:
        """Can this source compute GROUP BY keys / aggregates over the fragment's rows?"""
        return False

    def accepts_bloom(self) -> bool:
        """Can a semi-join be sent as a Bloom filter instead of an exact key list?"""
        return False

    def close(self) -> None:
        pass
