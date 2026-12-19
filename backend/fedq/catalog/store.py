"""Metadata catalogue, stored in a local SQLite file (never in the user's data sources)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fedq.types import DataType

SCHEMA = """
CREATE TABLE IF NOT EXISTS source (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    config_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    latency_ms REAL NOT NULL DEFAULT 0,
    bandwidth_mbps REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS global_table (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES source(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    native_name TEXT NOT NULL,
    row_count INTEGER,
    avg_row_bytes REAL,
    analyzed_at REAL,
    UNIQUE (source_id, name)
);
CREATE TABLE IF NOT EXISTS global_column (
    id INTEGER PRIMARY KEY,
    table_id INTEGER NOT NULL REFERENCES global_table(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    native_path TEXT NOT NULL,
    type TEXT NOT NULL,
    nullable INTEGER NOT NULL DEFAULT 1,
    presence REAL,
    hidden INTEGER NOT NULL DEFAULT 0,
    ordinal INTEGER NOT NULL,
    UNIQUE (table_id, name)
);
CREATE TABLE IF NOT EXISTS column_stats (
    column_id INTEGER PRIMARY KEY REFERENCES global_column(id) ON DELETE CASCADE,
    ndv INTEGER, null_frac REAL, min_json TEXT, max_json TEXT, histogram_json TEXT, analyzed_at REAL
);
CREATE TABLE IF NOT EXISTS index_info (
    table_id INTEGER NOT NULL REFERENCES global_table(id) ON DELETE CASCADE,
    columns_json TEXT NOT NULL,
    is_unique INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS saved_query (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, sql TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '', created_at REAL
);
CREATE TABLE IF NOT EXISTS query_log (
    id TEXT PRIMARY KEY, sql TEXT NOT NULL, strategy TEXT NOT NULL, status TEXT NOT NULL, error TEXT,
    row_count INTEGER, duration_ms REAL, plan_json TEXT, metrics_json TEXT, started_at REAL NOT NULL
);
"""


@dataclass
class ColumnInfo:
    name: str
    native_path: str
    type: DataType
    nullable: bool = True
    presence: float | None = None  # MongoDB: fraction of sampled documents that have the field
    hidden: bool = False
    id: int | None = None
    stats: dict | None = None
    description: str | None = None  # business meaning, written by people; shown to the English-to-SQL model


@dataclass
class TableInfo:
    name: str
    native_name: str
    columns: list[ColumnInfo]
    source_id: int | None = None
    source_name: str | None = None
    source_kind: str | None = None
    row_count: int | None = None
    avg_row_bytes: float | None = None
    analyzed_at: float | None = None
    indexes: list[dict] = field(default_factory=list)
    id: int | None = None

    def column(self, name: str) -> ColumnInfo | None:
        for c in self.columns:
            if c.name == name and not c.hidden:
                return c
        return None

    @property
    def visible_columns(self) -> list[ColumnInfo]:
        return [c for c in self.columns if not c.hidden]


@dataclass
class SourceInfo:
    id: int
    name: str
    kind: str
    config: dict[str, Any]
    enabled: bool
    latency_ms: float
    bandwidth_mbps: float
    created_at: float

    def public(self) -> dict:
        d = asdict(self)
        d["config"] = {k: v for k, v in self.config.items() if "password" not in k.lower()}
        return d


class Catalog:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA foreign_keys = ON")
        self._con.executescript(SCHEMA)
        cols = {r[1] for r in self._con.execute("PRAGMA table_info(column_stats)")}
        if "mcv_json" not in cols:  # catalogues created before MCV lists existed
            self._con.execute("ALTER TABLE column_stats ADD COLUMN mcv_json TEXT")
        if "description" not in {r[1] for r in self._con.execute("PRAGMA table_info(global_column)")}:
            self._con.execute("ALTER TABLE global_column ADD COLUMN description TEXT")
        self._con.commit()

    def _q(self, sql: str, params=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._con.execute(sql, params).fetchall()

    def _x(self, sql: str, params=()) -> int:
        with self._lock:
            cur = self._con.execute(sql, params)
            self._con.commit()
            return cur.lastrowid

    # ---------- sources ----------
    def add_source(self, name: str, kind: str, config: dict, latency_ms=0.0, bandwidth_mbps=0.0) -> SourceInfo:
        sid = self._x(
            "INSERT INTO source (name, kind, config_json, latency_ms, bandwidth_mbps, created_at) VALUES (?,?,?,?,?,?)",
            (name, kind, json.dumps(config), latency_ms, bandwidth_mbps, time.time()),
        )
        return self.get_source(sid)

    def _source(self, r: sqlite3.Row) -> SourceInfo:
        return SourceInfo(
            id=r["id"], name=r["name"], kind=r["kind"], config=json.loads(r["config_json"]),
            enabled=bool(r["enabled"]), latency_ms=r["latency_ms"], bandwidth_mbps=r["bandwidth_mbps"],
            created_at=r["created_at"],
        )

    def get_source(self, ident: int | str) -> SourceInfo | None:
        col = "id" if isinstance(ident, int) else "name"
        rows = self._q(f"SELECT * FROM source WHERE {col} = ?", (ident,))
        return self._source(rows[0]) if rows else None

    def list_sources(self) -> list[SourceInfo]:
        return [self._source(r) for r in self._q("SELECT * FROM source ORDER BY id")]

    def update_source(self, sid: int, **fields) -> SourceInfo:
        allowed = {"name", "enabled", "latency_ms", "bandwidth_mbps", "config"}
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "config":
                self._x("UPDATE source SET config_json = ? WHERE id = ?", (json.dumps(v), sid))
            else:
                self._x(f"UPDATE source SET {k} = ? WHERE id = ?", (int(v) if k == "enabled" else v, sid))
        return self.get_source(sid)

    def delete_source(self, sid: int) -> None:
        self._x("DELETE FROM source WHERE id = ?", (sid,))

    # ---------- tables ----------
    def replace_tables(self, source_id: int, tables: list[TableInfo]) -> None:
        """Store freshly discovered tables, keeping user mappings (renames / hidden) for tables seen before."""
        with self._lock:
            old = {t.native_name: t for t in self.list_tables(source_id=source_id, include_disabled=True)}
            self._con.execute("DELETE FROM global_table WHERE source_id = ?", (source_id,))
            for t in tables:
                prev = old.get(t.native_name)
                name = prev.name if prev else t.name
                cur = self._con.execute(
                    "INSERT INTO global_table (source_id, name, native_name, row_count, avg_row_bytes) VALUES (?,?,?,?,?)",
                    (source_id, name, t.native_name, t.row_count, t.avg_row_bytes),
                )
                tid = cur.lastrowid
                prev_cols = {c.native_path: c for c in prev.columns} if prev else {}
                for i, c in enumerate(t.columns):
                    pc = prev_cols.get(c.native_path)
                    self._con.execute(
                        "INSERT INTO global_column (table_id, name, native_path, type, nullable, presence, hidden, "
                        "ordinal, description) VALUES (?,?,?,?,?,?,?,?,?)",
                        (tid, pc.name if pc else c.name, c.native_path,
                         (pc.type if pc else c.type).value, int(c.nullable), c.presence,
                         int(pc.hidden) if pc else int(c.hidden), i,
                         pc.description if pc and pc.description else c.description),
                    )
                for ix in t.indexes:
                    self._con.execute(
                        "INSERT INTO index_info (table_id, columns_json, is_unique) VALUES (?,?,?)",
                        (tid, json.dumps(ix["columns"]), int(ix.get("unique", False))),
                    )
            self._con.commit()

    def list_tables(self, source_id: int | None = None, include_disabled=False) -> list[TableInfo]:
        sql = ("SELECT t.*, s.name AS source_name, s.kind AS source_kind, s.enabled FROM global_table t "
               "JOIN source s ON s.id = t.source_id")
        conds, params = [], []
        if source_id is not None:
            conds.append("t.source_id = ?")
            params.append(source_id)
        if not include_disabled:
            conds.append("s.enabled = 1")
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY s.id, t.name"
        rows = self._q(sql, params)
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        cols_by_table: dict[int, list[ColumnInfo]] = {i: [] for i in ids}
        for c in self._q(
            f"SELECT c.*, st.ndv, st.null_frac, st.min_json, st.max_json, st.histogram_json, st.mcv_json, st.analyzed_at "
            f"FROM global_column c LEFT JOIN column_stats st ON st.column_id = c.id "
            f"WHERE c.table_id IN ({marks}) ORDER BY c.table_id, c.ordinal", ids,
        ):
            stats = None
            if c["analyzed_at"] is not None:
                stats = {
                    "ndv": c["ndv"], "null_frac": c["null_frac"],
                    "min": json.loads(c["min_json"]) if c["min_json"] else None,
                    "max": json.loads(c["max_json"]) if c["max_json"] else None,
                    "histogram": json.loads(c["histogram_json"]) if c["histogram_json"] else None,
                    "mcv": json.loads(c["mcv_json"]) if c["mcv_json"] else None,
                }
            cols_by_table[c["table_id"]].append(ColumnInfo(
                id=c["id"], name=c["name"], native_path=c["native_path"], type=DataType(c["type"]),
                nullable=bool(c["nullable"]), presence=c["presence"], hidden=bool(c["hidden"]), stats=stats,
                description=c["description"],
            ))
        idx_by_table: dict[int, list[dict]] = {i: [] for i in ids}
        for ix in self._q(f"SELECT * FROM index_info WHERE table_id IN ({marks})", ids):
            idx_by_table[ix["table_id"]].append({"columns": json.loads(ix["columns_json"]), "unique": bool(ix["is_unique"])})
        return [
            TableInfo(
                id=r["id"], name=r["name"], native_name=r["native_name"], columns=cols_by_table[r["id"]],
                source_id=r["source_id"], source_name=r["source_name"], source_kind=r["source_kind"],
                row_count=r["row_count"], avg_row_bytes=r["avg_row_bytes"], analyzed_at=r["analyzed_at"],
                indexes=idx_by_table[r["id"]],
            )
            for r in rows
        ]

    def find_tables(self, name: str, source_name: str | None = None) -> list[TableInfo]:
        return [t for t in self.list_tables()
                if t.name == name and (source_name is None or t.source_name == source_name)]

    def rename_table(self, table_id: int, new_name: str) -> None:
        self._x("UPDATE global_table SET name = ? WHERE id = ?", (new_name, table_id))

    def update_column(self, column_id: int, name: str | None = None, type: str | None = None,
                      hidden: bool | None = None, description: str | None = None) -> None:
        if description is not None:
            self._x("UPDATE global_column SET description = ? WHERE id = ?", (description.strip() or None, column_id))
        if name is not None:
            self._x("UPDATE global_column SET name = ? WHERE id = ?", (name, column_id))
        if type is not None:
            self._x("UPDATE global_column SET type = ? WHERE id = ?", (DataType(type).value, column_id))
        if hidden is not None:
            self._x("UPDATE global_column SET hidden = ? WHERE id = ?", (int(hidden), column_id))

    def save_stats(self, table_id: int, row_count: int, avg_row_bytes: float, col_stats: dict[int, dict]) -> None:
        now = time.time()
        with self._lock:
            self._con.execute("UPDATE global_table SET row_count=?, avg_row_bytes=?, analyzed_at=? WHERE id=?",
                              (row_count, avg_row_bytes, now, table_id))
            for cid, s in col_stats.items():
                self._con.execute(
                    "INSERT OR REPLACE INTO column_stats (column_id, ndv, null_frac, min_json, max_json, "
                    "histogram_json, analyzed_at, mcv_json) VALUES (?,?,?,?,?,?,?,?)",
                    (cid, s.get("ndv"), s.get("null_frac"), json.dumps(s.get("min"), default=str),
                     json.dumps(s.get("max"), default=str), json.dumps(s.get("histogram"), default=str), now,
                     json.dumps(s.get("mcv"), default=str) if s.get("mcv") else None),
                )
            self._con.commit()

    # ---------- query log & saved queries ----------
    def log_query(self, entry: dict) -> None:
        self._x(
            "INSERT OR REPLACE INTO query_log (id, sql, strategy, status, error, row_count, duration_ms, plan_json, "
            "metrics_json, started_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (entry["id"], entry["sql"], entry["strategy"], entry["status"], entry.get("error"),
             entry.get("row_count"), entry.get("duration_ms"), json.dumps(entry.get("plan"), default=str),
             json.dumps(entry.get("metrics"), default=str), entry["started_at"]),
        )

    def history(self, limit=100) -> list[dict]:
        rows = self._q("SELECT id, sql, strategy, status, error, row_count, duration_ms, started_at, metrics_json "
                       "FROM query_log ORDER BY started_at DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            d = dict(r)
            m = json.loads(d.pop("metrics_json") or "null") or {}
            d["rows_transferred"] = m.get("rows_transferred")
            d["bytes_transferred"] = m.get("bytes_transferred")
            out.append(d)
        return out

    def get_logged_query(self, qid: str) -> dict | None:
        rows = self._q("SELECT * FROM query_log WHERE id = ?", (qid,))
        if not rows:
            return None
        d = dict(rows[0])
        d["plan"] = json.loads(d.pop("plan_json") or "null")
        d["metrics"] = json.loads(d.pop("metrics_json") or "null")
        return d

    def saved_queries(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM saved_query ORDER BY id")]

    def save_query(self, name: str, sql: str, tags: str = "") -> int:
        return self._x("INSERT INTO saved_query (name, sql, tags, created_at) VALUES (?,?,?,?)",
                       (name, sql, tags, time.time()))

    def delete_saved_query(self, qid: int) -> None:
        self._x("DELETE FROM saved_query WHERE id = ?", (qid,))
