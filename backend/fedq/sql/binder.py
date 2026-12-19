"""Parse SQL (sqlglot) and bind it against the global catalogue.

Output is a BoundQuery: tables with their sources, predicates classified as
local / join / residual, and the "top" of the query (aggregation, HAVING,
projection, ORDER BY, LIMIT) expressed in FedQ's own IR.
"""

from __future__ import annotations

import calendar
import datetime as dt
import difflib
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from fedq.catalog.store import Catalog, SourceInfo, TableInfo
from fedq.sql import ir
from fedq.types import DataType, comparable


class QueryError(Exception):
    def __init__(self, message: str, kind: str = "binding", line: int | None = None, col: int | None = None):
        super().__init__(message)
        self.message = message
        self.kind = kind  # syntax | binding | unsupported | execution
        self.line = line
        self.col = col

    def to_dict(self) -> dict:
        return {"message": self.message, "kind": self.kind, "line": self.line, "col": self.col}


def unsupported(feature: str) -> QueryError:
    return QueryError(f"{feature} is not supported yet (see docs/01-requirements.md, FR-4)", "unsupported")


@dataclass
class TableRef:
    alias: str
    table: TableInfo
    source: SourceInfo


@dataclass
class JoinEdge:
    left: ir.Col
    right: ir.Col

    def aliases(self) -> tuple[str, str]:
        return self.left.alias, self.right.alias

    def as_expr(self) -> ir.Expr:
        return ir.Cmp("=", self.left, self.right)

    def __str__(self) -> str:
        return f"{self.left} = {self.right}"


@dataclass
class BoundQuery:
    sql: str
    tables: list[TableRef]
    local_preds: dict[str, list[ir.Expr]]
    join_edges: list[JoinEdge]
    residual_preds: list[ir.Expr]
    grouped: bool
    group_keys: list[ir.Expr]
    aggregates: list[ir.Agg]
    having: ir.Expr | None
    select: list[tuple[str, ir.Expr]]  # over Slots when grouped, else over base columns
    order_extra: list[ir.Expr]  # hidden expressions appended after select outputs, for ORDER BY
    order_by: list[tuple[int, bool]]  # (index into select + order_extra, descending)
    limit: int | None
    distinct: bool
    needed: dict[str, list[ir.Col]] = field(default_factory=dict)  # columns needed above the scans

    def table(self, alias: str) -> TableRef:
        for t in self.tables:
            if t.alias == alias:
                return t
        raise KeyError(alias)


def parse(sql: str) -> exp.Expression:
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError as e:
        err = e.errors[0] if e.errors else {}
        msg = err.get("description") or str(e)
        raise QueryError(f"syntax error: {msg}", "syntax", err.get("line"), err.get("col")) from e
    if tree is None:
        raise QueryError("empty query", "syntax")
    return tree


def _add_months(d: dt.date, months: int) -> dt.date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return d.replace(year=y, month=m, day=day)


def _arith_type(op: str, a: DataType, b: DataType) -> DataType:
    if op != "/" and a == DataType.INT and b == DataType.INT:
        return DataType.INT
    return DataType.FLOAT


class Binder:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    # ------------------------------------------------------------------ entry
    def bind(self, sql: str) -> BoundQuery:
        tree = parse(sql)
        if not isinstance(tree, exp.Select):
            raise unsupported(f"{type(tree).__name__.upper()} statements (only SELECT is supported)")
        self._check_unsupported(tree)
        self.tables: list[TableRef] = []
        self._bind_from(tree)

        # WHERE + ON conditions (all joins are inner, so they are equivalent)
        preds: list[ir.Expr] = []
        where = tree.args.get("where")
        if where is not None:
            preds += ir.conjuncts(self._expr(where.this))
        for j in tree.args.get("joins") or []:
            on = j.args.get("on")
            if on is not None:
                preds += ir.conjuncts(self._expr(on))
        normalised: list[ir.Expr] = []
        for p in preds:
            normalised += self._normalise_or(p) if isinstance(p, ir.Or) else [p]
        preds = list(dict.fromkeys(normalised))
        for p in preds:
            if ir.contains_agg(p):
                raise QueryError("aggregate functions are not allowed in WHERE; use HAVING")
            if p.type not in (DataType.BOOL, DataType.NULL):
                raise QueryError(f"WHERE condition `{p}` is not a boolean expression")

        # SELECT list
        self.select_raw: list[tuple[str, ir.Expr]] = []
        for item in tree.expressions:
            self._bind_select_item(item)
        self.select_alias = {name: e for name, e in self.select_raw}

        group_node = tree.args.get("group")
        raw_keys = [self._expr(g, allow_select_alias=True) for g in (group_node.expressions if group_node else [])]
        having_node = tree.args.get("having")
        having_raw = self._expr(having_node.this, allow_select_alias=True) if having_node is not None else None
        grouped = bool(raw_keys) or any(ir.contains_agg(e) for _, e in self.select_raw) or (
            having_raw is not None)

        # ORDER BY: position, select alias, or expression
        order_items = []
        order_node = tree.args.get("order")
        for o in (order_node.expressions if order_node else []):
            desc = bool(o.args.get("desc"))
            node = o.this
            if isinstance(node, exp.Literal) and not node.is_string:
                pos = int(node.this)
                if not 1 <= pos <= len(self.select_raw):
                    raise QueryError(f"ORDER BY position {pos} is not in the select list")
                order_items.append((("pos", pos - 1), desc))
                continue
            if isinstance(node, exp.Column) and not node.table and node.name.lower() in self.select_alias:
                names = [n for n, _ in self.select_raw]
                order_items.append((("pos", names.index(node.name.lower())), desc))
                continue
            order_items.append((("expr", self._expr(node, allow_select_alias=True)), desc))

        aggregates: list[ir.Agg] = []
        if grouped:
            keys = list(dict.fromkeys(raw_keys))
            key_slot = {k: i for i, k in enumerate(keys)}

            def lift(e: ir.Expr, where_: str) -> ir.Expr:
                def fn(node):
                    if node in key_slot:
                        return ir.Slot(key_slot[node], str(node), node.type)
                    if isinstance(node, ir.Agg):
                        if node not in aggregates:
                            aggregates.append(node)
                        return ir.Slot(len(keys) + aggregates.index(node), str(node), node.type)
                    if isinstance(node, ir.Col):
                        raise QueryError(f"column {node} in {where_} must appear in GROUP BY or be inside an "
                                         f"aggregate function")
                    return None
                return ir.transform(e, fn)

            select = [(n, lift(e, "SELECT")) for n, e in self.select_raw]
            having = lift(having_raw, "HAVING") if having_raw is not None else None
            order_exprs = [(lift(v, "ORDER BY") if k == "expr" else None, k, v, d) for (k, v), d in order_items]
            # Slots for aggregates registered after keys: fix indices now that all aggregates are known
            group_keys = keys
        else:
            select = list(self.select_raw)
            having = None
            order_exprs = [(v if k == "expr" else None, k, v, d) for (k, v), d in order_items]
            group_keys = []

        order_extra: list[ir.Expr] = []
        order_by: list[tuple[int, bool]] = []
        for lifted, kind, v, desc in order_exprs:
            if kind == "pos":
                order_by.append((v, desc))
                continue
            match = next((i for i, (_, e) in enumerate(select) if e == lifted), None)
            if match is not None:
                order_by.append((match, desc))
            else:
                order_extra.append(lifted)
                order_by.append((len(select) + len(order_extra) - 1, desc))

        distinct = bool(tree.args.get("distinct"))
        if distinct and order_extra:
            raise QueryError("with SELECT DISTINCT, ORDER BY expressions must appear in the select list")

        limit = None
        lim = tree.args.get("limit")
        if lim is not None:
            node = lim.args.get("expression") or lim.this
            if not isinstance(node, exp.Literal) or node.is_string:
                raise QueryError("LIMIT must be a number")
            limit = int(node.this)

        # classify predicates
        local: dict[str, list[ir.Expr]] = {t.alias: [] for t in self.tables}
        edges: list[JoinEdge] = []
        residual: list[ir.Expr] = []
        for p in preds:
            aliases = p.aliases()
            if len(aliases) == 1:
                local[next(iter(aliases))].append(p)
            elif (isinstance(p, ir.Cmp) and p.op == "=" and isinstance(p.left, ir.Col)
                  and isinstance(p.right, ir.Col) and p.left.alias != p.right.alias):
                edges.append(JoinEdge(p.left, p.right))
            else:
                residual.append(p)

        bq = BoundQuery(
            sql=sql, tables=self.tables, local_preds=local, join_edges=edges, residual_preds=residual,
            grouped=grouped, group_keys=group_keys, aggregates=aggregates, having=having, select=select,
            order_extra=order_extra, order_by=order_by, limit=limit, distinct=distinct,
        )
        bq.needed = self._needed(bq)
        return bq

    # ------------------------------------------------------------------ helpers
    def _check_unsupported(self, tree: exp.Select) -> None:
        for node in tree.walk():
            if node is tree:
                continue
            if isinstance(node, (exp.Select, exp.Subquery)):
                raise unsupported("subqueries")
            if isinstance(node, exp.Window):
                raise unsupported("window functions")
            if isinstance(node, exp.Union):
                raise unsupported("UNION")
        if tree.args.get("with") or tree.args.get("with_"):
            raise unsupported("WITH (common table expressions)")

    def _bind_from(self, tree: exp.Select) -> None:
        frm = tree.args.get("from") or tree.args.get("from_")
        if frm is None:
            raise QueryError("query has no FROM clause")
        self._add_table(frm.this)
        for j in tree.args.get("joins") or []:
            side = (j.args.get("side") or "").upper()
            kind = (j.args.get("kind") or "").upper()
            if side in ("LEFT", "RIGHT", "FULL") or kind in ("OUTER", "SEMI", "ANTI"):
                raise unsupported(f"{side or kind} JOIN (only inner joins)")
            if j.args.get("using"):
                raise unsupported("JOIN ... USING (write ON a.x = b.x)")
            self._add_table(j.this)

    def _add_table(self, node: exp.Expression) -> None:
        if not isinstance(node, exp.Table):
            raise unsupported("subqueries in FROM")
        name = node.name.lower()
        source_name = node.args.get("db").name if node.args.get("db") else None
        alias = (node.alias or name).lower()
        if any(t.alias == alias for t in self.tables):
            raise QueryError(f"table alias '{alias}' is used twice; give each table a different alias")
        found = self.catalog.find_tables(name, source_name)
        if not found:
            all_names = sorted({t.name for t in self.catalog.list_tables()})
            hint = difflib.get_close_matches(name, all_names, 1)
            where = f" in source '{source_name}'" if source_name else ""
            raise QueryError(f"table '{name}' not found{where}" + (f"; did you mean '{hint[0]}'?" if hint else ""))
        if len(found) > 1:
            opts = ", ".join(f"{t.source_name}.{t.name}" for t in found)
            raise QueryError(f"table '{name}' exists in more than one source ({opts}); qualify it, e.g. {opts.split(', ')[0]}")
        t = found[0]
        self.tables.append(TableRef(alias, t, self.catalog.get_source(t.source_id)))

    def _bind_select_item(self, item: exp.Expression) -> None:
        name = None
        node = item
        if isinstance(item, exp.Alias):
            name = item.alias.lower()
            node = item.this
        if isinstance(node, exp.Star):
            for t in self.tables:
                for c in t.table.visible_columns:
                    self.select_raw.append((c.name, ir.Col(t.alias, c.name, c.type)))
            return
        if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
            t = self._table_by_alias(node.table.lower())
            for c in t.table.visible_columns:
                self.select_raw.append((c.name, ir.Col(t.alias, c.name, c.type)))
            return
        e = self._expr(node)
        if name is None:
            name = e.name if isinstance(e, ir.Col) else node.sql(dialect="postgres").lower()
        self.select_raw.append((name, e))

    def _table_by_alias(self, alias: str) -> TableRef:
        for t in self.tables:
            if t.alias == alias:
                return t
        raise QueryError(f"unknown table or alias '{alias}' (tables in this query: "
                         f"{', '.join(t.alias for t in self.tables)})")

    def _column(self, node: exp.Column, allow_select_alias: bool) -> ir.Expr:
        cname = node.name.lower()
        if node.table:
            t = self._table_by_alias(node.table.lower())
            c = t.table.column(cname)
            if c is None:
                hint = difflib.get_close_matches(cname, [x.name for x in t.table.visible_columns], 1)
                raise QueryError(f"column '{cname}' does not exist in {t.table.name} ({t.alias})"
                                 + (f"; did you mean '{hint[0]}'?" if hint else ""))
            return ir.Col(t.alias, c.name, c.type)
        hits = [(t, t.table.column(cname)) for t in self.tables if t.table.column(cname) is not None]
        if len(hits) == 1:
            t, c = hits[0]
            return ir.Col(t.alias, c.name, c.type)
        if len(hits) > 1:
            opts = " or ".join(f"{t.alias}.{cname}" for t, _ in hits)
            raise QueryError(f"column '{cname}' is ambiguous; write {opts}")
        if allow_select_alias and cname in getattr(self, "select_alias", {}):
            return self.select_alias[cname]
        all_cols = [c.name for t in self.tables for c in t.table.visible_columns]
        hint = difflib.get_close_matches(cname, all_cols, 1)
        raise QueryError(f"column '{cname}' not found" + (f"; did you mean '{hint[0]}'?" if hint else ""))

    def _literal(self, node: exp.Literal) -> ir.Lit:
        if node.is_string:
            return ir.Lit(node.this, DataType.TEXT)
        text = str(node.this)
        if text.lstrip("-").isdigit():
            return ir.Lit(int(text), DataType.INT)
        return ir.Lit(float(text), DataType.FLOAT)

    def _interval(self, node: exp.Interval) -> tuple[int, str]:
        value = node.this
        unit = node.args.get("unit")
        text = value.this if isinstance(value, exp.Literal) else value.sql()
        unit_name = unit.name.lower() if unit is not None else ""
        parts = str(text).split()
        if not unit_name and len(parts) == 2:
            text, unit_name = parts
        unit_name = unit_name.rstrip("s")
        if unit_name not in ("year", "month", "day"):
            raise unsupported(f"INTERVAL unit '{unit_name}'")
        return int(text), unit_name

    def _date_shift(self, d: dt.date, n: int, unit: str) -> dt.date:
        if unit == "year":
            return _add_months(d, 12 * n)
        if unit == "month":
            return _add_months(d, n)
        return d + dt.timedelta(days=n)

    def _expr(self, node: exp.Expression, allow_select_alias: bool = False) -> ir.Expr:
        E = lambda n: self._expr(n, allow_select_alias)

        if isinstance(node, exp.Paren):
            return E(node.this)
        if isinstance(node, exp.Column):
            return self._column(node, allow_select_alias)
        if isinstance(node, exp.Literal):
            return self._literal(node)
        if isinstance(node, exp.Boolean):
            return ir.Lit(bool(node.this), DataType.BOOL)
        if isinstance(node, exp.Null):
            return ir.Lit(None, DataType.NULL)
        if isinstance(node, exp.Cast):
            to = node.to.this
            inner = node.this
            if isinstance(inner, exp.Literal) and inner.is_string:
                try:
                    if to == exp.DataType.Type.DATE:
                        return ir.Lit(dt.date.fromisoformat(inner.this), DataType.DATE)
                    if to in (exp.DataType.Type.TIMESTAMP, exp.DataType.Type.DATETIME):
                        return ir.Lit(dt.datetime.fromisoformat(inner.this), DataType.TIMESTAMP)
                except ValueError as e:
                    raise QueryError(f"invalid date literal '{inner.this}'") from e
            raise unsupported("CAST on columns")
        if isinstance(node, exp.Neg):
            arg = E(node.this)
            if isinstance(arg, ir.Lit) and arg.type.numeric:
                return ir.Lit(-arg.value, arg.type)
            return ir.Neg(arg, arg.type)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div)):
            op = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/"}[type(node)]
            if isinstance(node.expression, exp.Interval) and op in "+-":
                left = E(node.this)
                n, unit = self._interval(node.expression)
                if isinstance(left, ir.Lit) and left.type == DataType.DATE:
                    return ir.Lit(self._date_shift(left.value, n if op == "+" else -n, unit), DataType.DATE)
                raise unsupported("date arithmetic on columns")
            left, right = E(node.this), E(node.expression)
            for side in (left, right):
                if not side.type.numeric and side.type != DataType.NULL:
                    raise QueryError(f"arithmetic needs numbers, but `{side}` is {side.type.value}")
            if (isinstance(left, ir.Lit) and isinstance(right, ir.Lit) and left.value is not None
                    and right.value is not None and not (op == "/" and right.value == 0)):
                v = {"+": lambda: left.value + right.value, "-": lambda: left.value - right.value,
                     "*": lambda: left.value * right.value, "/": lambda: left.value / right.value}[op]()
                return ir.Lit(v, _arith_type(op, left.type, right.type))  # constant folding
            return ir.Arith(op, left, right, _arith_type(op, left.type, right.type))
        cmp_map = {exp.EQ: "=", exp.NEQ: "<>", exp.LT: "<", exp.LTE: "<=", exp.GT: ">", exp.GTE: ">="}
        if type(node) in cmp_map:
            left, right = E(node.this), E(node.expression)
            if not comparable(left.type, right.type):
                raise QueryError(f"cannot compare `{left}` ({left.type.value}) with `{right}` ({right.type.value})")
            return ir.Cmp(cmp_map[type(node)], left, right)
        if isinstance(node, exp.And):
            return ir.make_and(ir.conjuncts(E(node.this)) + ir.conjuncts(E(node.expression)))
        if isinstance(node, exp.Or):
            def flat(e):
                return list(e.args) if isinstance(e, ir.Or) else [e]
            return ir.Or(tuple(flat(E(node.this)) + flat(E(node.expression))))
        if isinstance(node, exp.Not):
            inner = E(node.this)
            if isinstance(inner, ir.InList):
                return ir.InList(inner.arg, inner.values, not inner.negated)
            if isinstance(inner, ir.Like):
                return ir.Like(inner.arg, inner.pattern, not inner.negated)
            if isinstance(inner, ir.IsNull):
                return ir.IsNull(inner.arg, not inner.negated)
            return ir.Not(inner)
        if isinstance(node, exp.Between):
            arg, lo, hi = E(node.this), E(node.args["low"]), E(node.args["high"])
            return ir.And((ir.Cmp(">=", arg, lo), ir.Cmp("<=", arg, hi)))
        if isinstance(node, exp.In):
            if node.args.get("query") is not None:
                raise unsupported("IN (subquery)")
            arg = E(node.this)
            vals = []
            for v in node.expressions:
                lv = E(v)
                if not isinstance(lv, ir.Lit):
                    raise unsupported("IN lists with non-constant values")
                if not comparable(arg.type, lv.type):
                    raise QueryError(f"IN list value {lv} does not match the type of `{arg}`")
                vals.append(lv)
            return ir.InList(arg, tuple(vals))
        if isinstance(node, (exp.Like, exp.ILike)):
            if isinstance(node, exp.ILike):
                raise unsupported("ILIKE")
            arg, pat = E(node.this), E(node.expression)
            if not isinstance(pat, ir.Lit) or pat.type != DataType.TEXT:
                raise unsupported("LIKE with a non-constant pattern")
            if arg.type != DataType.TEXT:
                raise QueryError(f"LIKE needs text, but `{arg}` is {arg.type.value}")
            return ir.Like(arg, pat.value)
        if isinstance(node, exp.Is):
            if isinstance(node.expression, exp.Null):
                return ir.IsNull(E(node.this))
            raise unsupported("IS with values other than NULL")
        if isinstance(node, exp.Case):
            operand = node.this
            whens = []
            for when in node.args.get("ifs") or []:
                cond = E(when.this)
                if operand is not None:
                    cond = ir.Cmp("=", E(operand), cond)
                whens.append((cond, E(when.args["true"])))
            default = E(node.args["default"]) if node.args.get("default") is not None else None
            vtypes = [v.type for _, v in whens] + ([default.type] if default is not None else [])
            vtypes = [t for t in vtypes if t != DataType.NULL]
            rtype = DataType.FLOAT if any(t == DataType.FLOAT for t in vtypes) else (vtypes[0] if vtypes else DataType.NULL)
            return ir.Case(tuple(whens), default, rtype)
        if isinstance(node, exp.Extract):
            part = node.this.name.lower()
            if part not in ("year", "month", "day"):
                raise unsupported(f"EXTRACT({part.upper()})")
            arg = E(node.expression)
            if not arg.type.temporal:
                raise QueryError(f"EXTRACT needs a date, but `{arg}` is {arg.type.value}")
            return ir.Func(f"extract_{part}", (arg,), DataType.INT)
        for cls, fname in ((exp.Year, "extract_year"), (exp.Month, "extract_month"), (exp.Day, "extract_day")):
            if isinstance(node, cls):
                return ir.Func(fname, (E(node.this),), DataType.INT)
        if isinstance(node, (exp.Upper, exp.Lower)):
            return ir.Func(type(node).__name__.lower(), (E(node.this),), DataType.TEXT)
        if isinstance(node, exp.Length):
            return ir.Func("length", (E(node.this),), DataType.INT)
        if isinstance(node, exp.Substring):
            args = [E(node.this), E(node.args["start"])]
            if node.args.get("length") is not None:
                args.append(E(node.args["length"]))
            return ir.Func("substr", tuple(args), DataType.TEXT)
        if isinstance(node, exp.Round):
            arg = E(node.this)
            if not arg.type.numeric:
                raise QueryError(f"ROUND needs a number, but `{arg}` is {arg.type.value}")
            digits = node.args.get("decimals")
            d = E(digits) if digits is not None else ir.Lit(0, DataType.INT)
            if not isinstance(d, ir.Lit) or not isinstance(d.value, int):
                raise unsupported("ROUND with a non-constant number of digits")
            return ir.Func("round", (arg, d), arg.type)
        if isinstance(node, exp.Coalesce):
            args = [E(node.this)] + [E(a) for a in node.expressions]
            return ir.Func("coalesce", tuple(args), next((a.type for a in args if a.type != DataType.NULL), DataType.NULL))
        if isinstance(node, (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)):
            func = type(node).__name__.lower()
            inner = node.this
            distinct = False
            if isinstance(inner, exp.Distinct):
                distinct = True
                if len(inner.expressions) != 1:
                    raise unsupported("COUNT(DISTINCT with several columns)")
                inner = inner.expressions[0]
            if func == "count" and (inner is None or isinstance(inner, exp.Star)):
                return ir.Agg("count", None, False, DataType.INT)
            arg = self._expr(inner, allow_select_alias=False)
            if ir.contains_agg(arg):
                raise QueryError("aggregate functions cannot be nested")
            if func in ("sum", "avg") and not arg.type.numeric:
                raise QueryError(f"{func.upper()} needs numbers, but `{arg}` is {arg.type.value}")
            rtype = {"count": DataType.INT, "avg": DataType.FLOAT}.get(func, arg.type)
            if func == "sum":
                rtype = DataType.INT if arg.type == DataType.INT else DataType.FLOAT
            return ir.Agg(func, arg, distinct, rtype)
        if isinstance(node, exp.Interval):
            raise unsupported("INTERVAL outside of date + / - INTERVAL")
        raise unsupported(f"the expression `{node.sql()}`")

    @staticmethod
    def _normalise_or(p: ir.Or) -> list[ir.Expr]:
        """Rewrite an OR so more of it can be used by the optimiser.

        1. Factor out conjuncts common to every branch:
              (a AND b) OR (a AND c)  →  a AND (b OR c)
           This recovers join conditions written inside each branch (TPC-H Q19).
        2. For a remaining OR that spans several tables, derive an implied filter per table:
              (x.p AND y.q) OR (x.r AND y.s)  ⇒  (x.p OR x.r)   — pushable to x's source.
           The full OR is still applied after the join, so results are unchanged.
        """
        branches = [ir.conjuncts(b) for b in p.args]
        common = [c for c in branches[0] if all(c in b for b in branches[1:])]
        out: list[ir.Expr] = list(common)
        rest = [[c for c in b if c not in common] for b in branches]
        if any(not b for b in rest):
            return out  # one branch is now TRUE, so the OR is always true
        remaining = ir.Or(tuple(ir.make_and(b) for b in rest)) if common else p
        out.append(remaining)
        aliases = remaining.aliases()
        if len(aliases) > 1:
            for alias in sorted(aliases):
                parts = []
                for b in rest:
                    local = [c for c in b if c.aliases() == {alias}]
                    if not local:
                        break
                    parts.append(ir.make_and(local))
                else:
                    out.append(ir.Or(tuple(parts)))
        return out

    def _needed(self, bq: BoundQuery) -> dict[str, list[ir.Col]]:
        cols: list[ir.Col] = []
        exprs: list[ir.Expr] = [e.as_expr() for e in bq.join_edges] + bq.residual_preds
        if bq.grouped:
            exprs += bq.group_keys + [a for a in bq.aggregates if a.arg is not None]
        else:
            exprs += [e for _, e in bq.select] + bq.order_extra
        for e in exprs:
            cols += sorted(e.columns(), key=str)
        out: dict[str, list[ir.Col]] = {t.alias: [] for t in bq.tables}
        for c in dict.fromkeys(cols):
            out[c.alias].append(c)
        return out
