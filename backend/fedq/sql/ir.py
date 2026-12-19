"""FedQ's own expression representation.

The binder turns sqlglot's AST into these nodes. Everything after binding —
pushdown checks, SQL / Mongo generation, evaluation, cardinality estimation —
works on this IR only. Nodes are frozen dataclasses, so structurally equal
expressions compare and hash equal (used to match GROUP BY keys).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fedq.types import DataType


class Expr:
    type: DataType

    def children(self) -> tuple[Expr, ...]:
        return ()

    def walk(self):
        yield self
        for c in self.children():
            yield from c.walk()

    def columns(self) -> set[Col]:
        return {e for e in self.walk() if isinstance(e, Col)}

    def aliases(self) -> set[str]:
        return {c.alias for c in self.columns()}


@dataclass(frozen=True)
class Col(Expr):
    alias: str  # table alias in the query ("c"), or "" for derived columns
    name: str  # global column name
    type: DataType = field(default=DataType.TEXT, compare=False)

    def __str__(self) -> str:
        return f"{self.alias}.{self.name}" if self.alias else self.name


@dataclass(frozen=True)
class Lit(Expr):
    value: Any
    type: DataType

    def __str__(self) -> str:
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        if self.type == DataType.DATE:
            return f"DATE '{self.value.isoformat()}'"
        return str(self.value)


ARITH_OPS = ("+", "-", "*", "/")
CMP_OPS = ("=", "<>", "<", "<=", ">", ">=")
FLIP = {"=": "=", "<>": "<>", "<": ">", "<=": ">=", ">": "<", ">=": "<="}


@dataclass(frozen=True)
class Arith(Expr):
    op: str
    left: Expr
    right: Expr
    type: DataType = field(default=DataType.FLOAT, compare=False)

    def children(self):
        return (self.left, self.right)

    def __str__(self) -> str:
        return f"({self.left} {self.op} {self.right})"


@dataclass(frozen=True)
class Neg(Expr):
    arg: Expr
    type: DataType = field(default=DataType.FLOAT, compare=False)

    def children(self):
        return (self.arg,)

    def __str__(self) -> str:
        return f"-({self.arg})"


@dataclass(frozen=True)
class Cmp(Expr):
    op: str
    left: Expr
    right: Expr
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return (self.left, self.right)

    def __str__(self) -> str:
        return f"{self.left} {self.op} {self.right}"


@dataclass(frozen=True)
class And(Expr):
    args: tuple[Expr, ...]
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return self.args

    def __str__(self) -> str:
        return "(" + " AND ".join(map(str, self.args)) + ")"


@dataclass(frozen=True)
class Or(Expr):
    args: tuple[Expr, ...]
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return self.args

    def __str__(self) -> str:
        return "(" + " OR ".join(map(str, self.args)) + ")"


@dataclass(frozen=True)
class Not(Expr):
    arg: Expr
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return (self.arg,)

    def __str__(self) -> str:
        return f"NOT ({self.arg})"


@dataclass(frozen=True)
class InList(Expr):
    arg: Expr
    values: tuple[Lit, ...]
    negated: bool = False
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return (self.arg, *self.values)

    def __str__(self) -> str:
        return f"{self.arg} {'NOT ' if self.negated else ''}IN ({', '.join(map(str, self.values))})"


@dataclass(frozen=True)
class Like(Expr):
    arg: Expr
    pattern: str
    negated: bool = False
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return (self.arg,)

    def __str__(self) -> str:
        return f"{self.arg} {'NOT ' if self.negated else ''}LIKE '{self.pattern}'"


@dataclass(frozen=True)
class IsNull(Expr):
    arg: Expr
    negated: bool = False
    type: DataType = field(default=DataType.BOOL, compare=False)

    def children(self):
        return (self.arg,)

    def __str__(self) -> str:
        return f"{self.arg} IS {'NOT ' if self.negated else ''}NULL"


@dataclass(frozen=True)
class Case(Expr):
    whens: tuple[tuple[Expr, Expr], ...]
    default: Expr | None
    type: DataType = field(default=DataType.FLOAT, compare=False)

    def children(self):
        out: list[Expr] = []
        for c, v in self.whens:
            out += [c, v]
        if self.default is not None:
            out.append(self.default)
        return tuple(out)

    def __str__(self) -> str:
        parts = " ".join(f"WHEN {c} THEN {v}" for c, v in self.whens)
        tail = f" ELSE {self.default}" if self.default is not None else ""
        return f"CASE {parts}{tail} END"


@dataclass(frozen=True)
class Func(Expr):
    """Scalar functions: extract_year, extract_month, extract_day, upper, lower, length, substr, coalesce."""

    name: str
    args: tuple[Expr, ...]
    type: DataType = field(default=DataType.INT, compare=False)

    def children(self):
        return self.args

    def __str__(self) -> str:
        return f"{self.name}({', '.join(map(str, self.args))})"


AGG_FUNCS = ("count", "sum", "avg", "min", "max")


@dataclass(frozen=True)
class Agg(Expr):
    func: str  # count | sum | avg | min | max
    arg: Expr | None  # None = COUNT(*)
    distinct: bool = False
    type: DataType = field(default=DataType.FLOAT, compare=False)

    def children(self):
        return (self.arg,) if self.arg is not None else ()

    def __str__(self) -> str:
        inner = "*" if self.arg is None else (("DISTINCT " if self.distinct else "") + str(self.arg))
        return f"{self.func.upper()}({inner})"


@dataclass(frozen=True)
class Slot(Expr):
    """Reference to position i of an intermediate row (output of an aggregate)."""

    index: int
    label: str
    type: DataType = field(default=DataType.FLOAT, compare=False)

    def __str__(self) -> str:
        return self.label


def conjuncts(e: Expr | None) -> list[Expr]:
    if e is None:
        return []
    if isinstance(e, And):
        out: list[Expr] = []
        for a in e.args:
            out += conjuncts(a)
        return out
    return [e]


def make_and(preds: list[Expr]) -> Expr | None:
    if not preds:
        return None
    if len(preds) == 1:
        return preds[0]
    return And(tuple(preds))


def contains_agg(e: Expr) -> bool:
    return any(isinstance(x, Agg) for x in e.walk())


def transform(e: Expr, fn) -> Expr:
    """Bottom-up rewrite: fn(node) returns a replacement or None to keep rebuilding."""
    replaced = fn(e)
    if replaced is not None:
        return replaced
    if isinstance(e, Arith):
        return Arith(e.op, transform(e.left, fn), transform(e.right, fn), e.type)
    if isinstance(e, Neg):
        return Neg(transform(e.arg, fn), e.type)
    if isinstance(e, Cmp):
        return Cmp(e.op, transform(e.left, fn), transform(e.right, fn))
    if isinstance(e, And):
        return And(tuple(transform(a, fn) for a in e.args))
    if isinstance(e, Or):
        return Or(tuple(transform(a, fn) for a in e.args))
    if isinstance(e, Not):
        return Not(transform(e.arg, fn))
    if isinstance(e, InList):
        return InList(transform(e.arg, fn), e.values, e.negated)
    if isinstance(e, Like):
        return Like(transform(e.arg, fn), e.pattern, e.negated)
    if isinstance(e, IsNull):
        return IsNull(transform(e.arg, fn), e.negated)
    if isinstance(e, Case):
        return Case(
            tuple((transform(c, fn), transform(v, fn)) for c, v in e.whens),
            transform(e.default, fn) if e.default is not None else None,
            e.type,
        )
    if isinstance(e, Func):
        return Func(e.name, tuple(transform(a, fn) for a in e.args), e.type)
    if isinstance(e, Agg):
        return Agg(e.func, transform(e.arg, fn) if e.arg is not None else None, e.distinct, e.type)
    return e
