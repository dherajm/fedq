"""Engine-side physical operators (batch-at-a-time iterators).

Every operator exposes `schema` (what each row position holds), `batches()`
(an iterator of lists of tuples) and runtime stats for EXPLAIN ANALYZE.
"""

from __future__ import annotations

import itertools
import time
from collections import defaultdict
from collections.abc import Callable, Iterator

from fedq.sql import ir
from fedq.sql.evaluate import EvalError, column_resolver, compile_expr, compile_predicate
from fedq.types import row_bytes

Batch = list[tuple]
BATCH = 2048

_ids = itertools.count(1)


class ExecutionError(Exception):
    pass


class Operator:
    name = "Operator"

    def __init__(self, children: list[Operator], schema: list[ir.Expr]):
        self.id = f"n{next(_ids)}"
        self.children = children
        self.schema = schema
        self.est_rows: float | None = None
        self.est_cost: float | None = None
        self.rows_out = 0
        self.time_ms = 0.0  # inclusive wall time
        self.peak_bytes = 0  # memory held by this operator (hash tables, sort buffers)
        self.check: Callable[[], None] = lambda: None  # cancellation / timeout hook

    def batches(self) -> Iterator[Batch]:
        t0 = time.perf_counter()
        try:
            for b in self._run():
                if b:
                    self.rows_out += len(b)
                    self.check()
                    yield b
        except EvalError as e:
            raise ExecutionError(str(e)) from e
        finally:
            self.time_ms += (time.perf_counter() - t0) * 1000

    def _run(self) -> Iterator[Batch]:
        raise NotImplementedError

    def details(self) -> dict:
        return {}

    def label(self) -> str:
        return self.name

    def to_dict(self) -> dict:
        return {
            "id": self.id, "op": self.name, "label": self.label(), "details": self.details(),
            "est_rows": None if self.est_rows is None else round(self.est_rows, 1),
            "est_cost": None if self.est_cost is None else round(self.est_cost, 3),
            "act_rows": self.rows_out, "time_ms": round(self.time_ms, 3), "peak_bytes": self.peak_bytes,
            "children": [c.to_dict() for c in self.children],
        }


def _chunks(rows: list[tuple]) -> Iterator[Batch]:
    for i in range(0, len(rows), BATCH):
        yield rows[i:i + BATCH]


class FragmentResult(Operator):
    """Leaf: rows already fetched from a source by the scheduler."""

    name = "Fragment"

    def __init__(self, fragment, native, schema: list[ir.Col]):
        super().__init__([], list(schema))
        self.fragment = fragment
        self.native = native
        self.rows: list[tuple] = []
        self.fetch: dict = {}
        self.semijoin: dict | None = None  # set by the planner when this fragment is reduced by another

    def _run(self):
        yield from _chunks(self.rows)

    def label(self) -> str:
        names = ", ".join(f"{t.table.name} {t.alias}" if t.alias != t.table.name else t.table.name
                          for t in self.fragment.tables)
        return f"{self.fragment.source.name}: {names}"

    def details(self) -> dict:
        return {
            "fragment_id": self.fragment.id, "source": self.fragment.source.name,
            "source_kind": self.fragment.source.kind, "tables": [t.table.name for t in self.fragment.tables],
            "language": self.native.language, "native": self.native.text,
            "pushed_predicates": [str(p) for p in self.fragment.predicates],
            "columns": [str(c) for c in self.fragment.columns],
            **({"group_by": [str(k) for k in self.fragment.group_keys],
                "aggregates": [str(a) for a in self.fragment.aggregates]} if self.fragment.aggregated else {}),
            **({"semijoin": self.semijoin} if self.semijoin else {}),
            **self.fetch,
        }


class Filter(Operator):
    name = "Filter"

    def __init__(self, child: Operator, pred: ir.Expr):
        super().__init__([child], child.schema)
        self.pred = pred
        self.fn = compile_predicate(pred, child.schema)

    def _run(self):
        fn = self.fn
        for b in self.children[0].batches():
            out = [r for r in b if fn(r)]
            if out:
                yield out

    def label(self) -> str:
        return f"Filter {self.pred}"

    def details(self):
        return {"predicate": str(self.pred)}


class HashJoin(Operator):
    """Inner equi-join. Build a hash table on one input, stream the other through it.

    Expected O(|build| + |probe| + |output|) time, O(|build|) memory.
    Output rows are always left columns followed by right columns.
    """

    name = "HashJoin"

    def __init__(self, left: Operator, right: Operator, left_keys: list[ir.Expr], right_keys: list[ir.Expr],
                 build: str = "right"):
        super().__init__([left, right], left.schema + right.schema)
        self.left_keys, self.right_keys = left_keys, right_keys
        self.build = build
        lres, rres = column_resolver(left.schema), column_resolver(right.schema)
        self.lkey = self._key_fn([compile_expr(k, lres) for k in left_keys])
        self.rkey = self._key_fn([compile_expr(k, rres) for k in right_keys])
        self.build_rows = 0

    @staticmethod
    def _key_fn(fns):
        if len(fns) == 1:
            return fns[0]
        return lambda r: tuple(f(r) for f in fns)

    def _run(self):
        left, right = self.children
        if self.build == "right":
            build_op, probe_op, bkey, pkey = right, left, self.rkey, self.lkey
        else:
            build_op, probe_op, bkey, pkey = left, right, self.lkey, self.rkey
        table: dict = defaultdict(list)
        nbytes = 0
        for b in build_op.batches():
            for r in b:
                k = bkey(r)
                if k is None or (type(k) is tuple and None in k):
                    continue  # NULL never joins
                table[k].append(r)
                nbytes += row_bytes(r)
                self.build_rows += 1
        self.peak_bytes = nbytes
        if not table:
            for _ in probe_op.batches():  # drain so stats stay complete
                pass
            return
        get = table.get
        build_left = self.build == "left"
        for b in probe_op.batches():
            out = []
            for r in b:
                matches = get(pkey(r))
                if matches:
                    if build_left:
                        out.extend(m + r for m in matches)
                    else:
                        out.extend(r + m for m in matches)
            if out:
                for chunk in _chunks(out):
                    yield chunk

    def label(self) -> str:
        on = " AND ".join(f"{a} = {b}" for a, b in zip(self.left_keys, self.right_keys))
        return f"HashJoin {on}"

    def details(self):
        return {"on": [[str(a), str(b)] for a, b in zip(self.left_keys, self.right_keys)],
                "build_side": self.build, "build_rows": self.build_rows}


class CrossJoin(Operator):
    """Nested-loop cross product; only used when the query has no join condition between two tables."""

    name = "CrossJoin"

    def __init__(self, left: Operator, right: Operator):
        super().__init__([left, right], left.schema + right.schema)

    def _run(self):
        right_rows = [r for b in self.children[1].batches() for r in b]
        self.peak_bytes = sum(row_bytes(r) for r in right_rows)
        for b in self.children[0].batches():
            out = [lr + rr for lr in b for rr in right_rows]
            yield from _chunks(out)


class _AggState:
    __slots__ = ("count", "distinct", "func", "seen", "value")

    def __init__(self, func: str, distinct: bool):
        self.func, self.distinct = func, distinct
        self.count = 0
        self.value = None
        self.seen = set() if distinct else None

    def add(self, v):
        if v is None:
            return
        if self.distinct:
            if v in self.seen:
                return
            self.seen.add(v)
        self.count += 1
        f = self.func
        if f in ("sum", "avg"):
            self.value = v if self.value is None else self.value + v
        elif f == "min":
            if self.value is None or v < self.value:
                self.value = v
        elif f == "max":
            if self.value is None or v > self.value:
                self.value = v

    def result(self):
        if self.func == "count":
            return self.count
        if self.func == "avg":
            return None if self.count == 0 else self.value / self.count
        return self.value


class HashAggregate(Operator):
    """GROUP BY with a hash table of group key → accumulators. O(n) time, O(#groups) memory."""

    name = "HashAggregate"

    def __init__(self, child: Operator, keys: list[ir.Expr], aggs: list[ir.Agg]):
        schema = [ir.Slot(i, str(k), k.type) for i, k in enumerate(keys)] + \
                 [ir.Slot(len(keys) + i, str(a), a.type) for i, a in enumerate(aggs)]
        super().__init__([child], schema)
        self.keys, self.aggs = keys, aggs
        res = column_resolver(child.schema)
        self.key_fns = [compile_expr(k, res) for k in keys]
        self.arg_fns = [None if a.arg is None else compile_expr(a.arg, res) for a in aggs]

    def _run(self):
        groups: dict[tuple, list[_AggState]] = {}
        key_fns, arg_fns, aggs = self.key_fns, self.arg_fns, self.aggs
        for b in self.children[0].batches():
            for r in b:
                k = tuple(f(r) for f in key_fns)
                states = groups.get(k)
                if states is None:
                    states = [_AggState(a.func, a.distinct) for a in aggs]
                    groups[k] = states
                for s, f in zip(states, arg_fns):
                    if f is None:
                        s.count += 1  # COUNT(*)
                    else:
                        s.add(f(r))
        if not groups and not self.keys:
            groups[()] = [_AggState(a.func, a.distinct) for a in aggs]  # global aggregate over no rows
        self.peak_bytes = len(groups) * (16 + 16 * (len(self.keys) + len(aggs)))
        out = [k + tuple(s.result() for s in states) for k, states in groups.items()]
        yield from _chunks(out)

    def label(self) -> str:
        keys = ", ".join(map(str, self.keys)) or "(all rows)"
        return f"HashAggregate by {keys}"

    def details(self):
        return {"group_by": [str(k) for k in self.keys], "aggregates": [str(a) for a in self.aggs]}


class Project(Operator):
    name = "Project"

    def __init__(self, child: Operator, exprs: list[ir.Expr], names: list[str]):
        super().__init__([child], [ir.Col("", n) for n in names])
        self.exprs, self.names = exprs, names
        res = column_resolver(child.schema)
        self.fns = [compile_expr(e, res) for e in exprs]

    def _run(self):
        fns = self.fns
        for b in self.children[0].batches():
            yield [tuple(f(r) for f in fns) for r in b]

    def label(self) -> str:
        return "Project " + ", ".join(self.names)


class Distinct(Operator):
    name = "Distinct"

    def __init__(self, child: Operator):
        super().__init__([child], child.schema)

    def _run(self):
        seen = set()
        for b in self.children[0].batches():
            out = []
            for r in b:
                if r not in seen:
                    seen.add(r)
                    out.append(r)
            if out:
                yield out
        self.peak_bytes = len(seen) * 64


def _sort_key(i: int):
    # (is_null, value): NULLs sort last ascending and first descending, like PostgreSQL
    return lambda r: (r[i] is None, r[i]) if r[i] is not None else (True, 0)


class Sort(Operator):
    name = "Sort"

    def __init__(self, child: Operator, order: list[tuple[int, bool]], labels: list[str]):
        super().__init__([child], child.schema)
        self.order = order
        self.labels = labels

    def _run(self):
        rows = [r for b in self.children[0].batches() for r in b]
        self.peak_bytes = sum(row_bytes(r) for r in rows)
        for idx, desc in reversed(self.order):  # stable sorts, least significant key first
            rows.sort(key=_sort_key(idx), reverse=desc)
        yield from _chunks(rows)

    def label(self) -> str:
        return "Sort " + ", ".join(f"{lbl}{' DESC' if d else ''}" for lbl, (_, d) in zip(self.labels, self.order))


class Limit(Operator):
    name = "Limit"

    def __init__(self, child: Operator, n: int):
        super().__init__([child], child.schema)
        self.n = n

    def _run(self):
        left = self.n
        if left <= 0:
            return
        for b in self.children[0].batches():
            if len(b) >= left:
                yield b[:left]
                return
            left -= len(b)
            yield b

    def label(self) -> str:
        return f"Limit {self.n}"


class Strip(Operator):
    """Drop hidden ORDER BY columns from the final rows."""

    name = "Output"

    def __init__(self, child: Operator, keep: int):
        super().__init__([child], child.schema[:keep])
        self.keep = keep

    def _run(self):
        k = self.keep
        for b in self.children[0].batches():
            yield [r[:k] for r in b] if len(b[0]) != k else b
