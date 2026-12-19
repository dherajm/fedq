"""Compile IR expressions into Python closures over row tuples.

SQL three-valued logic: NULL is represented by None. Comparisons with NULL give
None (unknown); AND/OR follow the SQL truth tables; a filter keeps a row only
when the predicate is exactly True.
"""

from __future__ import annotations

import datetime as dt
import decimal
import operator
import re
from collections.abc import Callable
from typing import Any

from fedq.sql import ir

Row = tuple
Fn = Callable[[Row], Any]


class EvalError(Exception):
    pass


_CMP = {
    "=": operator.eq,
    "<>": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def like_to_regex(pattern: str) -> re.Pattern:
    out = []
    for ch in pattern:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def _norm(v):
    # datetime is a subclass of date; compare them on a common footing
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return v


def compile_expr(e: ir.Expr, resolve: Callable[[ir.Expr], int | None]) -> Fn:
    """resolve(node) returns a row index if the node is available directly in the row."""
    idx = resolve(e)
    if idx is not None:
        return operator.itemgetter(idx)

    if isinstance(e, ir.Lit):
        v = e.value
        return lambda r: v

    if isinstance(e, (ir.Col, ir.Slot, ir.Agg)):
        raise EvalError(f"column {e} is not available at this point of the plan")

    if isinstance(e, ir.Arith):
        lf, rf = compile_expr(e.left, resolve), compile_expr(e.right, resolve)
        op = e.op

        def arith(r):
            a, b = lf(r), rf(r)
            if a is None or b is None:
                return None
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if b == 0:
                raise EvalError("division by zero")
            return a / b

        return arith

    if isinstance(e, ir.Neg):
        f = compile_expr(e.arg, resolve)
        return lambda r: None if (v := f(r)) is None else -v

    if isinstance(e, ir.Cmp):
        lf, rf = compile_expr(e.left, resolve), compile_expr(e.right, resolve)
        cmp = _CMP[e.op]
        temporal = e.left.type.temporal or e.right.type.temporal

        def compare(r):
            a, b = lf(r), rf(r)
            if a is None or b is None:
                return None
            if temporal:
                a, b = _norm(a), _norm(b)
            return cmp(a, b)

        return compare

    if isinstance(e, ir.And):
        fs = [compile_expr(a, resolve) for a in e.args]

        def and_(r):
            unknown = False
            for f in fs:
                v = f(r)
                if v is False:
                    return False
                if v is None:
                    unknown = True
            return None if unknown else True

        return and_

    if isinstance(e, ir.Or):
        fs = [compile_expr(a, resolve) for a in e.args]

        def or_(r):
            unknown = False
            for f in fs:
                v = f(r)
                if v is True:
                    return True
                if v is None:
                    unknown = True
            return None if unknown else False

        return or_

    if isinstance(e, ir.Not):
        f = compile_expr(e.arg, resolve)
        return lambda r: None if (v := f(r)) is None else (not v)

    if isinstance(e, ir.InList):
        f = compile_expr(e.arg, resolve)
        values = [lit.value for lit in e.values if lit.value is not None]
        has_null = any(lit.value is None for lit in e.values)
        if e.arg.type.temporal:
            values = [_norm(v) for v in values]
        vs = set(values)
        neg = e.negated
        temporal = e.arg.type.temporal

        def in_(r):
            v = f(r)
            if v is None:
                return None
            if temporal:
                v = _norm(v)
            hit = v in vs
            if not hit and has_null:
                return None
            return (not hit) if neg else hit

        return in_

    if isinstance(e, ir.Like):
        f = compile_expr(e.arg, resolve)
        rx = like_to_regex(e.pattern)
        neg = e.negated

        def like(r):
            v = f(r)
            if v is None:
                return None
            hit = rx.match(v) is not None
            return (not hit) if neg else hit

        return like

    if isinstance(e, ir.IsNull):
        f = compile_expr(e.arg, resolve)
        if e.negated:
            return lambda r: f(r) is not None
        return lambda r: f(r) is None

    if isinstance(e, ir.Case):
        whens = [(compile_expr(c, resolve), compile_expr(v, resolve)) for c, v in e.whens]
        default = compile_expr(e.default, resolve) if e.default is not None else (lambda r: None)

        def case(r):
            for c, v in whens:
                if c(r) is True:
                    return v(r)
            return default(r)

        return case

    if isinstance(e, ir.Func):
        fs = [compile_expr(a, resolve) for a in e.args]
        name = e.name
        if name in ("extract_year", "extract_month", "extract_day"):
            attr = name.split("_")[1]
            f0 = fs[0]
            return lambda r: None if (v := f0(r)) is None else getattr(v, attr)
        if name == "upper":
            return lambda r: None if (v := fs[0](r)) is None else v.upper()
        if name == "lower":
            return lambda r: None if (v := fs[0](r)) is None else v.lower()
        if name == "length":
            return lambda r: None if (v := fs[0](r)) is None else len(v)
        if name == "substr":
            def substr(r):
                s = fs[0](r)
                start = fs[1](r)
                if s is None or start is None:
                    return None
                begin = max(start - 1, 0)
                if len(fs) > 2:
                    n = fs[2](r)
                    if n is None:
                        return None
                    return s[begin:start - 1 + n] if start - 1 + n > 0 else ""
                return s[begin:]
            return substr
        if name == "round":  # half away from zero, like PostgreSQL's numeric ROUND
            digits = e.args[1].value
            q = decimal.Decimal(1).scaleb(-digits)

            def rnd(r):
                v = fs[0](r)
                if v is None:
                    return None
                out = decimal.Decimal(repr(v)).quantize(q, rounding=decimal.ROUND_HALF_UP)
                return int(out) if isinstance(v, int) else float(out)
            return rnd
        if name == "coalesce":
            def coalesce(r):
                for f in fs:
                    v = f(r)
                    if v is not None:
                        return v
                return None
            return coalesce
        raise EvalError(f"unknown function {name}")

    raise EvalError(f"cannot evaluate {type(e).__name__}")


def column_resolver(schema: list[ir.Expr]) -> Callable[[ir.Expr], int | None]:
    """Resolver for a row whose positions hold the given expressions (usually Col nodes)."""
    pos = {}
    for i, c in enumerate(schema):
        pos.setdefault(c, i)

    def resolve(e: ir.Expr) -> int | None:
        if isinstance(e, ir.Slot):
            return e.index
        return pos.get(e)

    return resolve


def compile_predicate(e: ir.Expr | None, schema: list[ir.Expr]) -> Callable[[Row], bool]:
    if e is None:
        return lambda r: True
    f = compile_expr(e, column_resolver(schema))
    return lambda r: f(r) is True
