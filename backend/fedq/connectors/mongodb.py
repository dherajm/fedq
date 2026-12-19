"""MongoDB connector: schema inference by sampling, fragments → aggregation pipelines."""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections import defaultdict
from collections.abc import Iterator

from bson import Decimal128, ObjectId
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from fedq.catalog.store import ColumnInfo, TableInfo
from fedq.connectors.base import Batch, Connector, ConnectorError, NativeQuery
from fedq.planner.fragment import Fragment
from fedq.sql import ir
from fedq.sql.evaluate import like_to_regex
from fedq.types import DataType

MAX_DEPTH = 3


def _flatten(doc: dict, prefix: str = "", depth: int = 0):
    for k, v in doc.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict) and depth < MAX_DEPTH:
            yield from _flatten(v, path + ".", depth + 1)
        else:
            yield path, v


def _bson_type(v) -> DataType | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return DataType.BOOL
    if isinstance(v, int):
        return DataType.INT
    if isinstance(v, (float, Decimal128)):
        return DataType.FLOAT
    if isinstance(v, dt.datetime):
        return DataType.DATE if (v.hour, v.minute, v.second, v.microsecond) == (0, 0, 0, 0) else DataType.TIMESTAMP
    if isinstance(v, (str, ObjectId)):
        return DataType.TEXT
    return DataType.JSON


def _merge(types: set[DataType]) -> DataType:
    if not types:
        return DataType.TEXT
    if len(types) == 1:
        return next(iter(types))
    if types <= {DataType.INT, DataType.FLOAT}:
        return DataType.FLOAT
    if types <= {DataType.DATE, DataType.TIMESTAMP}:
        return DataType.TIMESTAMP
    return DataType.TEXT


def _get(doc: dict, path: str):
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


def _converter(t: DataType):
    def conv(v):
        if v is None:
            return None
        if isinstance(v, ObjectId):
            return str(v)
        if isinstance(v, Decimal128):
            v = float(v.to_decimal())
        if t == DataType.FLOAT and isinstance(v, int) and not isinstance(v, bool):
            return float(v)
        if t == DataType.DATE and isinstance(v, dt.datetime):
            return v.date()
        if t == DataType.TEXT and not isinstance(v, str):
            return str(v)
        if t == DataType.JSON and isinstance(v, (list, dict)):
            return json.dumps(v, default=str)
        return v
    return conv


def _to_bson(v):
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        return dt.datetime(v.year, v.month, v.day)
    return v


class MongoConnector(Connector):
    kind = "mongodb"
    _clients: dict[str, MongoClient] = {}

    @property
    def client(self) -> MongoClient:
        uri = self.source.config.get("uri", "mongodb://localhost:27017")
        if uri not in self._clients:
            self._clients[uri] = MongoClient(uri, serverSelectionTimeoutMS=3000)
        return self._clients[uri]

    @property
    def db(self):
        return self.client[self.source.config["database"]]

    def capabilities(self) -> dict[str, str]:
        return {
            "projection": "source", "filter": "source", "filter_like": "source",
            "filter_column_compare": "none", "filter_arithmetic": "none", "join": "none",
            "aggregate": "source", "order_limit": "none", "semijoin": "source", "indexes": "source",
        }

    def test(self) -> dict:
        t0 = time.perf_counter()
        try:
            info = self.client.server_info()
            self.db.list_collection_names()
        except PyMongoError as e:
            raise ConnectorError(f"cannot connect to MongoDB source '{self.source.name}': {e}") from e
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                "version": f"MongoDB {info.get('version')}", "database": self.source.config["database"]}

    def discover(self) -> list[TableInfo]:
        sample_size = int(self.source.config.get("sample_size", 1000))
        out = []
        try:
            for cname in sorted(self.db.list_collection_names()):
                if cname.startswith("system."):
                    continue
                coll = self.db[cname]
                n = coll.estimated_document_count()
                docs = list(coll.aggregate([{"$sample": {"size": sample_size}}])) if n else []
                seen: dict[str, set[DataType]] = defaultdict(set)
                present: dict[str, int] = defaultdict(int)
                order: list[str] = []
                for d in docs:
                    for path, v in _flatten(d):
                        if path not in present:
                            order.append(path)
                        present[path] += 1
                        t = _bson_type(v)
                        if t:
                            seen[path].add(t)
                cols = []
                for path in order:
                    ratio = present[path] / max(len(docs), 1)
                    cols.append(ColumnInfo(
                        name=re.sub(r"[^a-z0-9_]", "_", path.lower().replace(".", "_")),
                        native_path=path, type=_merge(seen[path]), nullable=True,
                        presence=round(ratio, 4), hidden=(path == "_id"),
                    ))
                indexes = []
                for ix in coll.list_indexes():
                    keys = [k for k in ix["key"].keys()]
                    if keys != ["_id"]:
                        indexes.append({"columns": [k.replace(".", "_").lower() for k in keys],
                                        "unique": bool(ix.get("unique"))})
                out.append(TableInfo(name=cname.lower(), native_name=cname, columns=cols, row_count=n,
                                     indexes=indexes))
        except PyMongoError as e:
            raise ConnectorError(f"MongoDB source '{self.source.name}' failed: {e}") from e
        return out

    # ----- predicate translation -----
    def _field(self, e: ir.Expr, frag: Fragment) -> str | None:
        if isinstance(e, ir.Col) and e.alias in frag.aliases:
            path = frag.native_column(e)
            return None if path == "_id" else path
        return None

    def _match(self, e: ir.Expr, frag: Fragment) -> dict | None:
        """Returns a $match document, or None if the predicate cannot be expressed safely."""
        if isinstance(e, ir.And):
            parts = [self._match(a, frag) for a in e.args]
            return None if any(p is None for p in parts) else {"$and": parts}
        if isinstance(e, ir.Or):
            parts = [self._match(a, frag) for a in e.args]
            return None if any(p is None for p in parts) else {"$or": parts}
        if isinstance(e, ir.Cmp):
            left, right, op = e.left, e.right, e.op
            if isinstance(left, ir.Lit) and isinstance(right, ir.Col):
                left, right, op = right, left, ir.FLIP[op]
            f = self._field(left, frag)
            if f is None or not isinstance(right, ir.Lit) or right.value is None:
                return None
            v = _to_bson(right.value)
            # SQL `<>` never matches NULL; Mongo's $ne would, so exclude null explicitly
            mop = {"=": "$eq", "<>": "$nin", "<": "$lt", "<=": "$lte", ">": "$gt", ">=": "$gte"}[op]
            return {f: {mop: [v, None]}} if op == "<>" else {f: {mop: v}}
        if isinstance(e, ir.InList):
            f = self._field(e.arg, frag)
            if f is None or any(lit.value is None for lit in e.values):
                return None
            vals = [_to_bson(lit.value) for lit in e.values]
            return {f: {"$nin": vals + [None]}} if e.negated else {f: {"$in": vals}}
        if isinstance(e, ir.Like):
            f = self._field(e.arg, frag)
            if f is None:
                return None
            rx = like_to_regex(e.pattern).pattern
            return {f: {"$not": re.compile(rx, re.DOTALL), "$ne": None}} if e.negated else {f: {"$regex": rx, "$options": "s"}}
        if isinstance(e, ir.IsNull):
            f = self._field(e.arg, frag)
            if f is None:
                return None
            return {f: {"$ne": None}} if e.negated else {f: None}
        return None

    def can_push(self, pred: ir.Expr, frag: Fragment) -> bool:
        return self._match(pred, frag) is not None

    # ----- aggregate translation ($group) -----
    def _agg_expr(self, e: ir.Expr, frag: Fragment):
        """IR -> aggregation-expression, or None. Only null-propagating arithmetic: Mongo's
        comparison operators order null below everything instead of returning unknown."""
        if isinstance(e, ir.Col):
            f = self._field(e, frag)
            return None if f is None else "$" + f
        if isinstance(e, ir.Lit):
            if isinstance(e.value, bool) or not isinstance(e.value, (int, float)):
                return None
            return e.value
        if isinstance(e, ir.Neg):
            a = self._agg_expr(e.arg, frag)
            return None if a is None else {"$multiply": [-1, a]}
        if isinstance(e, ir.Arith):
            a, b = self._agg_expr(e.left, frag), self._agg_expr(e.right, frag)
            if a is None or b is None or not (e.left.type.numeric and e.right.type.numeric):
                return None
            op = {"+": "$add", "-": "$subtract", "*": "$multiply", "/": "$divide"}.get(e.op)
            return None if op is None else {op: [a, b]}
        if isinstance(e, ir.Func) and e.name in ("extract_year", "extract_month", "extract_day"):
            a = self._agg_expr(e.args[0], frag)
            if a is None:
                return None
            part = {"extract_year": "$year", "extract_month": "$month", "extract_day": "$dayOfMonth"}[e.name]
            return {"$cond": [{"$eq": [{"$ifNull": [a, None]}, None]}, None, {part: a}]}
        return None

    def can_aggregate(self, frag: Fragment, keys: list[ir.Expr], aggs: list[ir.Agg]) -> bool:
        if len(frag.tables) != 1:
            return False
        if any(self._agg_expr(k, frag) is None for k in keys):
            return False
        for a in aggs:
            if a.distinct or a.func not in ("count", "sum", "avg", "min", "max"):
                return False
            if a.arg is not None and self._agg_expr(a.arg, frag) is None:
                return False
            if a.func in ("sum", "avg") and a.arg is not None and not a.arg.type.numeric:
                return False
        return True

    def _group_stage(self, frag: Fragment) -> dict:
        not_null = lambda x: {"$cond": [{"$eq": [{"$ifNull": [x, None]}, None]}, 0, 1]}
        group: dict = {"_id": {f"k{i}": {"$ifNull": [self._agg_expr(k, frag), None]}
                               for i, k in enumerate(frag.group_keys)}}
        for i, a in enumerate(frag.aggregates):
            if a.arg is None:
                group[f"a{i}"] = {"$sum": 1}
                continue
            x = self._agg_expr(a.arg, frag)
            if a.func == "count":
                group[f"a{i}"] = {"$sum": not_null(x)}
            elif a.func == "sum":  # SQL: SUM over no non-null values is NULL, Mongo says 0
                group[f"a{i}"] = {"$sum": x}
                group[f"n{i}"] = {"$sum": not_null(x)}
            else:
                group[f"a{i}"] = {f"${a.func}": x}
        return {"$group": group}

    def _pipeline(self, frag: Fragment) -> list[dict]:
        if len(frag.tables) != 1:
            raise ConnectorError("MongoDB fragments cover exactly one collection")
        conds = []
        for p in frag.predicates:
            m = self._match(p, frag)
            if m is None:
                raise ConnectorError(f"predicate {p} cannot run in MongoDB")
            conds.append(m)
        if frag.semijoin is not None:
            conds.append({frag.native_column(frag.semijoin[0]): {"$in": [_to_bson(k) for k in frag.semijoin_keys()]}})
        pipeline: list[dict] = []
        if conds:
            pipeline.append({"$match": conds[0] if len(conds) == 1 else {"$and": conds}})
        if frag.aggregated:
            pipeline.append(self._group_stage(frag))
            return pipeline
        proj = {"_id": 0}
        for c in frag.columns:
            path = frag.native_column(c)
            proj[path] = 1
            if path == "_id":
                proj["_id"] = 1
        pipeline.append({"$project": proj})
        return pipeline

    def translate(self, frag: Fragment) -> NativeQuery:
        pipeline = self._pipeline(frag)

        def show(v):
            if isinstance(v, re.Pattern):
                return {"$regex": v.pattern}
            if isinstance(v, dt.datetime):
                return {"$date": v.date().isoformat() if v.time() == dt.time() else v.isoformat()}
            if isinstance(v, list) and len(v) > 20:
                return [show(x) for x in v[:5]] + [f"... {len(v)} keys"]
            if isinstance(v, list):
                return [show(x) for x in v]
            if isinstance(v, dict):
                return {k: show(x) for k, x in v.items()}
            return v

        coll = frag.tables[0].table.native_name
        text = f"db.{coll}.aggregate(" + json.dumps(show(pipeline), indent=2) + ")"
        return NativeQuery("mongodb", text, pipeline)

    def _execute_grouped(self, frag: Fragment, pipeline: list[dict], batch_size: int) -> Iterator[Batch]:
        table = frag.tables[0].table
        key_convs = [_converter(k.type) if not isinstance(k, ir.Col) else _converter(table.column(k.name).type)
                     for k in frag.group_keys]

        def agg_value(i: int, a: ir.Agg, doc: dict):
            v = doc.get(f"a{i}")
            if a.func == "sum" and a.arg is not None and not doc.get(f"n{i}"):
                return None
            if a.func == "count" or (a.type == DataType.INT and isinstance(v, (int, float)) and a.func == "sum"):
                return int(v)
            if a.arg is not None and a.func in ("min", "max") and isinstance(a.arg, ir.Col):
                return _converter(table.column(a.arg.name).type)(v)
            return float(v) if isinstance(v, (int, float)) and a.type == DataType.FLOAT else v

        try:
            cur = self.db[table.native_name].aggregate(pipeline, batchSize=batch_size, allowDiskUse=True)
            batch: Batch = []
            for doc in cur:
                keys = doc["_id"] or {}
                row = tuple(conv(keys.get(f"k{i}")) for i, conv in enumerate(key_convs)) + \
                    tuple(agg_value(i, a, doc) for i, a in enumerate(frag.aggregates))
                batch.append(row)
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if not batch and not frag.group_keys:  # global aggregate over no rows: SQL still returns one row
                batch = [tuple(0 if a.func == "count" else None for a in frag.aggregates)]
            if batch:
                yield batch
        except PyMongoError as e:
            raise ConnectorError(f"MongoDB source '{self.source.name}' failed: {e}") from e

    def execute(self, frag: Fragment, batch_size: int = 2048) -> Iterator[Batch]:
        pipeline = self._pipeline(frag)
        if frag.aggregated:
            yield from self._execute_grouped(frag, pipeline, batch_size)
            return
        table = frag.tables[0].table
        getters = []
        for c in frag.columns:
            path = frag.native_column(c)
            conv = _converter(table.column(c.name).type)
            getters.append((path, conv))
        try:
            cur = self.db[table.native_name].aggregate(pipeline, batchSize=batch_size, allowDiskUse=True)
            batch: Batch = []
            for doc in cur:
                batch.append(tuple(conv(_get(doc, path)) for path, conv in getters))
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        except PyMongoError as e:
            raise ConnectorError(f"MongoDB source '{self.source.name}' failed: {e}") from e

    def preview(self, table: TableInfo, limit: int = 50) -> list[tuple]:
        cols = table.visible_columns
        convs = [(c.native_path, _converter(c.type)) for c in cols]
        return [tuple(conv(_get(d, p)) for p, conv in convs)
                for d in self.db[table.native_name].find({}, limit=limit)]
