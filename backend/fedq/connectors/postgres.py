"""PostgreSQL connector: turns fragments into parameterised SQL."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator

import psycopg
from psycopg.types.numeric import FloatLoader

from fedq.catalog.store import ColumnInfo, TableInfo
from fedq.connectors.base import Batch, Connector, ConnectorError, NativeQuery
from fedq.planner.fragment import Fragment
from fedq.sql import ir
from fedq.types import DataType

PG_TYPES = {
    "smallint": DataType.INT, "integer": DataType.INT, "bigint": DataType.INT,
    "numeric": DataType.FLOAT, "real": DataType.FLOAT, "double precision": DataType.FLOAT,
    "text": DataType.TEXT, "character varying": DataType.TEXT, "character": DataType.TEXT, "uuid": DataType.TEXT,
    "date": DataType.DATE,
    "timestamp without time zone": DataType.TIMESTAMP, "timestamp with time zone": DataType.TIMESTAMP,
    "boolean": DataType.BOOL, "json": DataType.JSON, "jsonb": DataType.JSON,
}


def qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class SqlBuilder:
    """IR → PostgreSQL SQL with %s placeholders. Literals always go through params."""

    def __init__(self, frag: Fragment):
        self.frag = frag
        self.params: list = []

    def col(self, c: ir.Col) -> str:
        return f"{qi(c.alias)}.{qi(self.frag.native_column(c))}"

    def expr(self, e: ir.Expr) -> str:
        if isinstance(e, ir.Col):
            return self.col(e)
        if isinstance(e, ir.Lit):
            if e.value is None:
                return "NULL"
            self.params.append(e.value)
            return "%s"
        if isinstance(e, ir.Arith):
            left, right = self.expr(e.left), self.expr(e.right)
            if e.op == "/":
                return f"({left}::float8 / {right})"
            return f"({left} {e.op} {right})"
        if isinstance(e, ir.Neg):
            return f"(-{self.expr(e.arg)})"
        if isinstance(e, ir.Cmp):
            return f"({self.expr(e.left)} {e.op} {self.expr(e.right)})"
        if isinstance(e, ir.And):
            return "(" + " AND ".join(self.expr(a) for a in e.args) + ")"
        if isinstance(e, ir.Or):
            return "(" + " OR ".join(self.expr(a) for a in e.args) + ")"
        if isinstance(e, ir.Not):
            return f"(NOT {self.expr(e.arg)})"
        if isinstance(e, ir.InList):
            vals = ", ".join(self.expr(v) for v in e.values)
            return f"({self.expr(e.arg)} {'NOT ' if e.negated else ''}IN ({vals}))"
        if isinstance(e, ir.Like):
            self.params.append(e.pattern)
            return f"({self.expr(e.arg)} {'NOT ' if e.negated else ''}LIKE %s)"
        if isinstance(e, ir.IsNull):
            return f"({self.expr(e.arg)} IS {'NOT ' if e.negated else ''}NULL)"
        if isinstance(e, ir.Case):
            whens = " ".join(f"WHEN {self.expr(c)} THEN {self.expr(v)}" for c, v in e.whens)
            tail = f" ELSE {self.expr(e.default)}" if e.default is not None else ""
            return f"(CASE {whens}{tail} END)"
        if isinstance(e, ir.Agg):
            if e.arg is None:
                return "COUNT(*)"
            arg = self.expr(e.arg)
            if e.arg.type == DataType.TEXT and e.func in ("min", "max"):
                arg += ' COLLATE "C"'  # byte order, like the engine and the oracle
            out = f"{e.func.upper()}({'DISTINCT ' if e.distinct else ''}{arg})"
            if e.func == "sum" and e.type == DataType.INT:
                out += "::bigint"  # SUM(bigint) is numeric in PostgreSQL
            return out
        if isinstance(e, ir.Func):
            if e.name.startswith("extract_"):
                return f"EXTRACT({e.name.split('_')[1].upper()} FROM {self.expr(e.args[0])})::int"
            if e.name == "round":  # PostgreSQL only rounds numeric to n digits
                cast = "::bigint" if e.type == DataType.INT else "::float8"
                return f"ROUND(({self.expr(e.args[0])})::numeric, {int(e.args[1].value)}){cast}"
            if e.name == "substr":
                return f"SUBSTR({', '.join(self.expr(a) for a in e.args)})"
            return f"{e.name.upper()}({', '.join(self.expr(a) for a in e.args)})"
        raise ConnectorError(f"cannot translate {type(e).__name__} to SQL")


POOL_SIZE = 8  # idle connections kept per source


class PostgresConnector(Connector):
    """Fragments reuse pooled connections: opening one costs 3-9 ms locally, often more than the
    query itself. Pooled connections are only used for read-only fragment queries."""

    kind = "postgres"

    def __init__(self, source):
        super().__init__(source)
        self._idle: list[tuple[str, psycopg.Connection]] = []
        self._pool_lock = threading.Lock()

    def _acquire(self) -> psycopg.Connection:
        dsn = self._dsn()
        with self._pool_lock:
            while self._idle:
                d, con = self._idle.pop()
                if d == dsn and not con.closed and con.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
                    return con
                con.close()
        return self._connect()

    def _release(self, con: psycopg.Connection, ok: bool) -> None:
        if ok and not con.closed and con.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
            with self._pool_lock:
                if len(self._idle) < POOL_SIZE:
                    self._idle.append((self._dsn(), con))
                    return
        con.close()

    def close(self) -> None:
        with self._pool_lock:
            idle, self._idle = self._idle, []
        for _, con in idle:
            con.close()

    def _dsn(self) -> str:
        cfg = self.source.config
        dsn = cfg.get("dsn", "")
        if cfg.get("password_env"):
            pw = os.environ.get(cfg["password_env"])
            if pw:
                dsn += f" password={pw}"
        return dsn

    def _connect(self) -> psycopg.Connection:
        try:
            con = psycopg.connect(self._dsn(), connect_timeout=5)
        except psycopg.Error as e:
            raise ConnectorError(f"cannot connect to PostgreSQL source '{self.source.name}': {e}") from e
        con.adapters.register_loader("numeric", FloatLoader)
        return con

    @property
    def schema(self) -> str:
        return self.source.config.get("schema", "public")

    def capabilities(self) -> dict[str, str]:
        return {
            "projection": "source", "filter": "source", "filter_like": "source",
            "filter_column_compare": "source", "filter_arithmetic": "source", "join": "source",
            "aggregate": "source", "order_limit": "none", "semijoin": "source", "indexes": "source",
        }

    def test(self) -> dict:
        t0 = time.perf_counter()
        with self._connect() as con:
            version = con.execute("SHOW server_version").fetchone()[0]
            db = con.execute("SELECT current_database()").fetchone()[0]
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                "version": f"PostgreSQL {version}", "database": db}

    def discover(self) -> list[TableInfo]:
        with self._connect() as con:
            cols = con.execute(
                "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = %s ORDER BY table_name, ordinal_position", [self.schema]).fetchall()
            counts = dict(con.execute(
                "SELECT c.relname, GREATEST(c.reltuples, 0)::bigint FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'r'",
                [self.schema]).fetchall())
            idx_rows = con.execute(
                "SELECT t.relname, array_agg(a.attname ORDER BY k.n), ix.indisunique FROM pg_index ix "
                "JOIN pg_class t ON t.oid = ix.indrelid JOIN pg_class i ON i.oid = ix.indexrelid "
                "JOIN pg_namespace ns ON ns.oid = t.relnamespace "
                "CROSS JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, n) "
                "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
                "WHERE ns.nspname = %s GROUP BY t.relname, i.relname, ix.indisunique", [self.schema]).fetchall()
            tables: dict[str, TableInfo] = {}
            for tname, cname, dtype, nullable in cols:
                t = tables.setdefault(tname, TableInfo(name=tname.lower(), native_name=tname, columns=[]))
                t.columns.append(ColumnInfo(name=cname.lower(), native_path=cname,
                                            type=PG_TYPES.get(dtype, DataType.TEXT), nullable=nullable == "YES"))
            for tname, t in tables.items():
                n = counts.get(tname, 0)
                if n == 0:  # never analysed: count exactly
                    n = con.execute(f"SELECT count(*) FROM {qi(self.schema)}.{qi(tname)}").fetchone()[0]
                t.row_count = n
            for tname, colnames, unique in idx_rows:
                if tname in tables:
                    tables[tname].indexes.append({"columns": [c.lower() for c in colnames], "unique": unique})
        return list(tables.values())

    def can_push(self, pred: ir.Expr, frag: Fragment) -> bool:
        return True  # PostgreSQL evaluates every expression FedQ supports

    def can_aggregate(self, frag: Fragment, keys: list[ir.Expr], aggs: list[ir.Agg]) -> bool:
        return True

    def _sql(self, frag: Fragment) -> tuple[str, list]:
        b = SqlBuilder(frag)
        if frag.aggregated:
            select = ", ".join(b.expr(e) for e in frag.group_keys + frag.aggregates)
        else:
            select = ", ".join(b.col(c) for c in frag.columns) or "1"
        froms = ", ".join(f"{qi(self.schema)}.{qi(t.table.native_name)} AS {qi(t.alias)}" for t in frag.tables)
        conds = [b.expr(p) for p in frag.join_predicates + frag.predicates]
        if frag.semijoin is not None:
            col = frag.semijoin[0]
            b.params.append(frag.semijoin_keys())
            conds.append(f"{b.col(col)} = ANY(%s)")
        sql = f"SELECT {select} FROM {froms}"
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        if frag.aggregated and frag.group_keys:
            sql += " GROUP BY " + ", ".join(str(i + 1) for i in range(len(frag.group_keys)))
        return sql, b.params

    def translate(self, frag: Fragment) -> NativeQuery:
        sql, params = self._sql(frag)
        shown = sql
        for p in params:
            if isinstance(p, list):
                lit = f"ARRAY[{len(p)} keys]"
            elif isinstance(p, str):
                lit = "'" + p.replace("'", "''") + "'"
            elif hasattr(p, "isoformat"):
                lit = f"DATE '{p.isoformat()}'"
            else:
                lit = str(p)
            shown = shown.replace("%s", lit, 1)
        return NativeQuery("sql", shown, (sql, params))

    def execute(self, frag: Fragment, batch_size: int = 2048) -> Iterator[Batch]:
        sql, params = self._sql(frag)
        con = self._acquire()
        ok = False
        try:
            with con.transaction(), con.cursor(name=f"fedq_{frag.id}") as cur:
                cur.itersize = batch_size
                cur.execute(sql, params)
                while True:
                    rows = cur.fetchmany(batch_size)
                    if not rows:
                        break
                    yield rows
            ok = True
        except psycopg.Error as e:
            raise ConnectorError(f"PostgreSQL source '{self.source.name}' failed: {e}") from e
        finally:
            self._release(con, ok)

    def preview(self, table: TableInfo, limit: int = 50) -> list[tuple]:
        cols = ", ".join(qi(c.native_path) for c in table.visible_columns)
        with self._connect() as con:
            return con.execute(f"SELECT {cols} FROM {qi(self.schema)}.{qi(table.native_name)} LIMIT %s",
                               [limit]).fetchall()
