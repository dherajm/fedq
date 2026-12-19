"""A fragment is the part of a plan that one source executes in its own language."""

from __future__ import annotations

from dataclasses import dataclass, field

from fedq.catalog.store import SourceInfo, TableInfo
from fedq.sql import ir


@dataclass
class FragmentTable:
    alias: str
    table: TableInfo


@dataclass
class Fragment:
    id: str
    source: SourceInfo
    tables: list[FragmentTable]
    columns: list[ir.Col]  # output columns, in order
    predicates: list[ir.Expr] = field(default_factory=list)  # evaluated at the source
    join_predicates: list[ir.Expr] = field(default_factory=list)  # same-source joins (only if tables > 1)
    # semi-join reduction, filled at run time: (column, keys). keys is a list of values (sent as an
    # IN-list) or a BloomFilter (file sources only; may let a few non-matching rows through)
    semijoin: tuple[ir.Col, object] | None = None
    # aggregate pushdown: when set, the fragment returns one row per group laid out as
    # group_keys + aggregates (the same layout as the engine's HashAggregate)
    group_keys: list[ir.Expr] | None = None
    aggregates: list[ir.Agg] = field(default_factory=list)

    @property
    def aggregated(self) -> bool:
        return self.group_keys is not None

    def semijoin_keys(self) -> list:
        """Exact key list (PostgreSQL / MongoDB). Bloom filters are only handed to file connectors."""
        keys = self.semijoin[1]
        if not isinstance(keys, list):
            raise TypeError("this source needs an exact key list, not a Bloom filter")
        return keys

    @property
    def aliases(self) -> list[str]:
        return [t.alias for t in self.tables]

    def table_for(self, alias: str) -> TableInfo:
        for t in self.tables:
            if t.alias == alias:
                return t.table
        raise KeyError(alias)

    def native_column(self, col: ir.Col) -> str:
        info = self.table_for(col.alias).column(col.name)
        if info is None:
            raise KeyError(f"{col} not in {self.table_for(col.alias).name}")
        return info.native_path
