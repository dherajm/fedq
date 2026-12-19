"""Turn a BoundQuery into a physical plan for a given execution strategy.

Strategies (docs/04-evaluation-plan.md §2):
  baseline_full      fetch every table whole; filter, join (FROM order) and aggregate in the engine
  baseline_pushdown  push filters and projections to sources; join in FROM order
  optimized          pushdown + same-source join pushdown + cost-based join order + build-side choice
                     + GROUP BY pushdown (single-fragment queries) + cost-based semi-join reduction
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

from fedq.connectors.base import Connector
from fedq.executor import operators as op
from fedq.optimizer.cardinality import Estimator
from fedq.optimizer.cost import CostModel, scans_table
from fedq.optimizer.joinorder import JoinProblem, PlanTree, solve
from fedq.planner.fragment import Fragment, FragmentTable
from fedq.sql import ir
from fedq.sql.binder import BoundQuery

STRATEGIES = {
    "baseline_full": {"pushdown": False, "merge": False, "join_order": "written", "build": "right",
                      "aggregate": False, "semijoin": False},
    "baseline_pushdown": {"pushdown": True, "merge": False, "join_order": "written", "build": "right",
                          "aggregate": False, "semijoin": False},
    "optimized": {"pushdown": True, "merge": True, "join_order": "auto", "build": "smaller",
                  "aggregate": True, "semijoin": True},
}
STRATEGY_LABELS = {
    "baseline_full": "Baseline 1: fetch everything",
    "baseline_pushdown": "Baseline 2: filter & project at sources",
    "optimized": "Optimised: pushdown + cost-based joins",
}
DP_LIMIT = 10  # above this many tables, "auto" switches from DP to greedy

# semi-join reduction
SJ_MAX_REDUCTION = 0.9     # skip candidates that would remove almost nothing
SJ_MAX_EXACT_KEYS = 50_000  # longest IN-list sent to PostgreSQL / MongoDB
SJ_BLOOM_MIN_KEYS = 2_000   # file sources get a Bloom filter instead of a key list above this
SJ_BLOOM_FP = 0.01
KEY_BYTES = 9.0
SJ_MIN_GAIN_MS = 2.0       # a semi-join must be expected to save at least this much…
SJ_MIN_GAIN_FRAC = 0.05    # …and this fraction of the fetch critical path (estimates have error bars)             # bytes per key in an IN-list (what value_bytes gives an int)


@dataclass
class PlanOptions:
    join_algorithm: str | None = None  # override: written | dp_left | dp_bushy | greedy_card | goo
    semijoin: bool = True  # only used by strategies that allow it (optimized); False for ablations
    aggregate_pushdown: bool = True


@dataclass
class SemiJoin:
    """Fetch `producer` first, then send its distinct `producer_col` values to `consumer` as a filter
    on `consumer_col`. Valid because every join edge is an AND-ed condition of an inner join."""
    producer: op.FragmentResult
    producer_col: ir.Col
    consumer: op.FragmentResult
    consumer_col: ir.Col
    est_keys: float
    est_reduction: float  # expected fraction of consumer rows kept
    est_saving: float  # estimated ms saved, filled when chosen
    bloom: bool
    reduced_cost: float = 0.0  # estimated fetch cost of the consumer once reduced

@dataclass
class PhysicalPlan:
    strategy: str
    bq: BoundQuery
    root: op.Operator
    leaves: list[op.FragmentResult]
    optimizer: dict
    notes: list[str] = field(default_factory=list)
    output_names: list[str] = field(default_factory=list)
    semijoins: list[SemiJoin] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "strategy": self.strategy,
            "strategy_label": STRATEGY_LABELS.get(self.strategy, self.strategy),
            "optimizer": self.optimizer,
            "notes": self.notes,
            "fragments": [leaf.to_dict() for leaf in self.leaves],
            "semijoins": [{"producer": s.producer.fragment.id, "consumer": s.consumer.fragment.id,
                           "on": f"{s.producer_col} → {s.consumer_col}", "mode": "bloom" if s.bloom else "exact",
                           "est_keys": round(s.est_keys), "est_kept": round(s.est_reduction, 4)}
                          for s in self.semijoins],
            "root": self.root.to_dict(),
            "query_graph": {
                "nodes": [{"alias": t.alias, "table": t.table.name, "source": t.source.name,
                           "source_kind": t.source.kind, "rows": t.table.row_count,
                           "local_predicates": [str(p) for p in self.bq.local_preds.get(t.alias, [])]}
                          for t in self.bq.tables],
                "edges": [{"left": e.left.alias, "right": e.right.alias, "on": str(e)} for e in self.bq.join_edges],
            },
        }


class Planner:
    def __init__(self, connectors: dict[int, Connector], cost_model: CostModel | None = None):
        self.connectors = connectors
        self.cost = cost_model or CostModel()
        self._frag_ids = itertools.count(1)

    def plan(self, bq: BoundQuery, strategy: str = "optimized", options: PlanOptions | None = None) -> PhysicalPlan:
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy '{strategy}' (choose from {', '.join(STRATEGIES)})")
        opts = options or PlanOptions()
        cfg = STRATEGIES[strategy]
        self.bq, self.cfg = bq, cfg
        self.est = Estimator(bq)
        aliases = [t.alias for t in bq.tables]
        self.aliases = aliases
        notes: list[str] = []

        # which local predicates each source can evaluate
        self.pushed: dict[str, list[ir.Expr]] = {}
        self.engine_local: dict[str, list[ir.Expr]] = {}
        for t in bq.tables:
            conn = self.connectors[t.source.id]
            probe = Fragment("probe", t.source, [FragmentTable(t.alias, t.table)], [])
            pushed, kept = [], []
            for p in bq.local_preds[t.alias]:
                (pushed if cfg["pushdown"] and conn.can_push(p, probe) else kept).append(p)
            self.pushed[t.alias], self.engine_local[t.alias] = pushed, kept
            if cfg["pushdown"] and kept:
                notes.append(f"{t.source.name} cannot evaluate {', '.join(map(str, kept))}; FedQ filters "
                             f"{t.alias} after fetching it")

        # join ordering
        algo = opts.join_algorithm or cfg["join_order"]
        if algo == "auto":
            algo = "dp_bushy" if len(aliases) <= DP_LIMIT else "goo"
        index = {a: i for i, a in enumerate(aliases)}
        adj = [0] * len(aliases)
        for e in bq.join_edges:
            i, j = index[e.left.alias], index[e.right.alias]
            adj[i] |= 1 << j
            adj[j] |= 1 << i
        self.index = index
        problem = JoinProblem(
            n=len(aliases), names=aliases, adj=adj,
            join_rows=lambda m: self.est.join_size(self._set(m)),
            leaf_cost=self._leaf_cost, join_cost=self.cost.hash_join,
            build_policy=cfg["build"],
        )
        tree, info = solve(problem, algo)
        info["strategy"] = strategy

        self.leaves: list[op.FragmentResult] = []
        self.applied_residual: set[int] = set()
        root = self._build(tree)
        self.agg_pushed = False
        if cfg["aggregate"] and opts.aggregate_pushdown and bq.grouped:
            self._push_aggregate(root, notes)
        semijoins = self._plan_semijoins(notes) if cfg["semijoin"] and opts.semijoin else []
        for leaf in self.leaves:
            if len(leaf.fragment.tables) > 1:
                notes.append(f"joined {', '.join(leaf.fragment.aliases)} inside {leaf.fragment.source.name} "
                             f"(same source, cheaper than fetching separately)")
        if any(t.cross for t in _all_nodes(tree)):
            notes.append("the query has tables with no join condition between them; FedQ uses a cross product")
        root = self._top(root)
        return PhysicalPlan(strategy, bq, root, self.leaves, info, notes, [n for n, _ in bq.select], semijoins)

    # ------------------------------------------------------------ aggregate pushdown
    def _group_estimate(self, rows_in: float) -> float:
        bq = self.bq
        if not bq.group_keys:
            return 1.0
        groups = 1.0
        for k in bq.group_keys:
            groups *= self.est.ndv(k) if isinstance(k, ir.Col) else 10.0
        return max(min(groups, rows_in), 1.0)

    def _push_aggregate(self, root: op.Operator, notes: list[str]) -> None:
        """A query that runs entirely in one fragment can have its GROUP BY done by the source."""
        bq = self.bq
        if len(self.leaves) != 1 or root is not self.leaves[0]:
            return  # joins or engine-side filters above the fragment
        if any(id(p) not in self.applied_residual for p in bq.residual_preds):
            return
        leaf = self.leaves[0]
        frag = leaf.fragment
        conn = self.connectors[frag.source.id]
        if not conn.can_aggregate(frag, bq.group_keys, bq.aggregates):
            notes.append(f"{frag.source.name} cannot compute this GROUP BY; FedQ aggregates after fetching")
            return
        frag.group_keys, frag.aggregates = list(bq.group_keys), list(bq.aggregates)
        leaf.native = conn.translate(frag)
        leaf.schema = [ir.Slot(i, str(k), k.type) for i, k in enumerate(bq.group_keys)] + \
                      [ir.Slot(len(bq.group_keys) + i, str(a), a.type) for i, a in enumerate(bq.aggregates)]
        rows_in = leaf.est_rows or 1.0
        leaf.est_rows = self._group_estimate(rows_in)
        self.agg_pushed = True
        where = "inside the file connector" if conn.capabilities().get("aggregate") == "connector" else "by the source"
        notes.append(f"GROUP BY computed {where} ({frag.source.name}): about {leaf.est_rows:,.0f} groups "
                     f"come back instead of about {rows_in:,.0f} rows")

    # ------------------------------------------------------------ semi-join reduction
    def _scanned(self, kind: str, aliases: list[str], sj_col: ir.Col | None = None) -> float:
        return sum(self.est.table_rows(a) for a in aliases
                   if scans_table(kind, self.bq.table(a).table, a, self.pushed[a],
                                  sj_col.name if sj_col is not None and sj_col.alias == a else None))

    def _fetch_cost(self, leaf: op.FragmentResult, rows: float, sj_col: ir.Col | None = None,
                    sent: float = 0.0) -> float:
        """Estimated time to fetch a fragment returning `rows` rows; with a semi-join on sj_col the
        source may use an index on it."""
        frag = leaf.fragment
        src = frag.source
        scanned = self._scanned(src.kind, frag.aliases, sj_col)
        cost = self.cost.fragment(src, rows, self.cost.width(frag.columns), len(frag.columns), scanned)
        if sent:  # keys travel to the source before the query runs
            cost += self.cost.network(src, sent) - self.cost.network(src, 0)
        return cost

    def _makespan(self, base: dict[str, float], deps: dict[str, str], override: dict[str, float]) -> float:
        """Critical path of the fetch DAG (enough workers assumed): a fragment starts when its producer ends."""
        finish: dict[str, float] = {}

        def end(fid: str, depth: int = 0) -> float:
            if fid not in finish:
                start = end(deps[fid], depth + 1) if fid in deps and depth < 32 else 0.0
                finish[fid] = start + override.get(fid, base[fid])
            return finish[fid]

        return max((end(f) for f in base), default=0.0)

    def _plan_semijoins(self, notes: list[str]) -> list[SemiJoin]:
        """Greedy with one step of lookahead. Each round re-evaluates every candidate against the plan so
        far (a producer that is itself reduced sends fewer keys), scores it by its own gain or, if larger,
        its gain plus the best follow-up it enables — chains such as customers → orders → order_items only
        pay off as a pair — and adds the best while it clears the margin. Gain = shorter critical path of
        the fetch DAG + engine work saved on the removed rows."""
        leaf_of = {a: leaf for leaf in self.leaves for a in leaf.fragment.aliases}
        edges = []
        for e in self.bq.join_edges:
            for pcol, ccol in ((e.left, e.right), (e.right, e.left)):
                p, c = leaf_of[pcol.alias], leaf_of[ccol.alias]
                if p is not c:
                    edges.append((p, pcol, c, ccol))
        base = {leaf.fragment.id: self._fetch_cost(leaf, max(leaf.est_rows or 1.0, 1.0)) for leaf in self.leaves}
        k = self.cost.k
        cpu = min(k.c_build, k.c_probe)

        def options(deps: dict[str, str], eff: dict[str, float]):
            for p, pcol, c, ccol in edges:
                cid, pid = c.fragment.id, p.fragment.id
                if cid in deps or self._reaches(deps, pid, cid):
                    continue  # one reduction per fragment, no cycles
                sj = self._evaluate_semijoin(p, pcol, c, ccol, eff.get(pid))
                if sj is not None:
                    yield sj

        def apply(sj: SemiJoin, deps, reduced, eff):
            cid = sj.consumer.fragment.id
            rows = max(sj.consumer.est_rows or 1.0, 1.0)
            return ({**deps, cid: sj.producer.fragment.id}, {**reduced, cid: sj.reduced_cost},
                    {**eff, cid: rows * sj.est_reduction})

        def gain(sj: SemiJoin, deps, reduced, eff, before: float) -> tuple[float, tuple]:
            state = apply(sj, deps, reduced, eff)
            after = self._makespan(base, state[0], state[1])
            removed = max(sj.consumer.est_rows or 1.0, 1.0) * (1 - sj.est_reduction)
            return before - after + removed * cpu, state

        deps: dict[str, str] = {}
        reduced: dict[str, float] = {}
        eff: dict[str, float] = {}
        chosen: list[SemiJoin] = []
        while True:
            now = self._makespan(base, deps, reduced)
            best, best_score, best_gain = None, 0.0, 0.0
            for a in options(deps, eff):
                g_a, (d1, r1, e1) = gain(a, deps, reduced, eff, now)
                score = g_a
                mid = self._makespan(base, d1, r1)
                for b in options(d1, e1):
                    g_b, _ = gain(b, d1, r1, e1, mid)
                    score = max(score, g_a + g_b)
                if score > best_score:
                    best, best_score, best_gain = a, score, g_a
            if best is None or best_score < max(SJ_MIN_GAIN_MS, SJ_MIN_GAIN_FRAC * now):
                break
            best.est_saving = best_gain
            deps, reduced, eff = apply(best, deps, reduced, eff)
            cid, pid = best.consumer.fragment.id, best.producer.fragment.id
            chosen.append(best)
            best.consumer.semijoin = {
                "from_fragment": pid, "producer_column": str(best.producer_col), "column": str(best.consumer_col),
                "mode": "bloom" if best.bloom else "exact", "est_keys": round(best.est_keys),
                "est_kept": round(best.est_reduction, 4), "est_gain_ms": round(best_score, 3),
            }
            notes.append(f"semi-join: fetch {pid} ({best.producer.fragment.source.name}) first, "
                         f"then send its {best.producer_col} values to {best.consumer.fragment.source.name} "
                         f"as {'a Bloom filter' if best.bloom else 'a key list'} on {best.consumer_col} — "
                         f"expected to keep about {best.est_reduction * 100:.0f}% of {cid}'s rows"
                         + (f" and save about {best_gain:.1f} ms" if best_gain >= 1 else
                            f" (on its own it saves little; it enables the next reduction, ~{best_score:.0f} ms together)"))
        return chosen

    @staticmethod
    def _reaches(deps: dict[str, str], start: str, target: str) -> bool:
        """Is `target` an (indirect) producer of `start`?"""
        seen = set()
        x: str | None = start
        while x is not None and x not in seen:
            if x == target:
                return True
            seen.add(x)
            x = deps.get(x)
        return False

    def _evaluate_semijoin(self, p: op.FragmentResult, pcol: ir.Col, c: op.FragmentResult, ccol: ir.Col,
                           producer_rows: float | None = None) -> SemiJoin | None:
        """producer_rows: the producer's expected output if it is itself reduced (default: its estimate)."""
        if p.fragment.aggregated or c.fragment.aggregated or pcol not in p.schema:
            return None
        conn = self.connectors[c.fragment.source.id]
        if conn.capabilities().get("semijoin", "none") == "none":
            return None
        keys = min(self.est.ndv(pcol), max(producer_rows or p.est_rows or 1.0, 1.0))
        kept = min(1.0, keys / max(self.est.ndv(ccol), 1.0))
        if kept > SJ_MAX_REDUCTION:
            return None
        bloom = conn.accepts_bloom() and keys >= SJ_BLOOM_MIN_KEYS
        if not bloom and keys > SJ_MAX_EXACT_KEYS:
            return None
        if bloom:
            kept = min(1.0, kept + SJ_BLOOM_FP)
            sent = -keys * math.log(SJ_BLOOM_FP) / (math.log(2) ** 2) / 8
        else:
            sent = keys * KEY_BYTES
        c_rows = max(c.est_rows or 1.0, 1.0)
        reduced_cost = self._fetch_cost(c, c_rows * kept, sj_col=ccol, sent=sent)
        return SemiJoin(p, pcol, c, ccol, keys, kept, 0.0, bloom, reduced_cost)

    # ------------------------------------------------------------ fragments
    def _set(self, mask: int) -> frozenset[str]:
        return frozenset(a for i, a in enumerate(self.aliases) if mask >> i & 1)

    def _fragment_tables(self, mask: int) -> list[str]:
        return [a for i, a in enumerate(self.aliases) if mask >> i & 1]

    def _residual_inside(self, aliases: set[str]) -> list[ir.Expr]:
        return [p for p in self.bq.residual_preds if p.aliases() <= aliases]

    def _fragment_columns(self, aliases: list[str]) -> list[ir.Col]:
        bq, inside = self.bq, set(aliases)
        if not self.cfg["pushdown"]:
            cols = [ir.Col(a, c.name, c.type) for a in aliases for c in bq.table(a).table.visible_columns]
            return cols
        exprs: list[ir.Expr] = []
        exprs += (bq.group_keys + [a for a in bq.aggregates if a.arg is not None]) if bq.grouped else \
            ([e for _, e in bq.select] + bq.order_extra)
        for e in bq.join_edges:
            if (e.left.alias in inside) != (e.right.alias in inside):
                exprs.append(e.as_expr())
        exprs += [p for p in bq.residual_preds if not p.aliases() <= inside or len(aliases) == 1]
        for a in aliases:
            exprs += self.engine_local[a]
        wanted = {c for e in exprs for c in e.columns() if c.alias in inside}
        order = {a: i for i, a in enumerate(aliases)}
        cols = []
        for a in aliases:
            for c in bq.table(a).table.visible_columns:
                col = ir.Col(a, c.name, c.type)
                if col in wanted:
                    cols.append(col)
        if not cols:  # e.g. COUNT(*): fetch the narrowest column
            a = aliases[0]
            c = min(bq.table(a).table.visible_columns, key=lambda c: self.cost.width([ir.Col(a, c.name, c.type)]))
            cols = [ir.Col(a, c.name, c.type)]
        cols.sort(key=lambda c: order[c.alias])
        return cols

    def _can_merge(self, aliases: list[str]) -> bool:
        if len(aliases) == 1:
            return True
        if not self.cfg["merge"]:
            return False
        sources = {self.bq.table(a).source.id for a in aliases}
        if len(sources) != 1:
            return False
        conn = self.connectors[next(iter(sources))]
        if not conn.supports_joins():
            return False
        # every engine-side predicate must be pushable too, or the fragment could not be self-contained
        return all(not self.engine_local[a] for a in aliases)

    def _fetched_rows(self, aliases: list[str], rows_after_filters: float) -> float:
        """Rows the source returns: the estimate before the predicates FedQ evaluates after fetching."""
        if not self.cfg["pushdown"]:
            return float(self.est.table_rows(aliases[0]))
        sel = 1.0
        for a in aliases:
            for p in self.engine_local[a]:
                sel *= max(self.est.selectivity(p), 1e-6)
        cap = 1.0
        for a in aliases:
            cap *= self.est.table_rows(a)
        return min(rows_after_filters / sel, cap)

    def _leaf_cost(self, mask: int) -> float | None:
        aliases = self._fragment_tables(mask)
        if not self._can_merge(aliases):
            return None
        rows = self._fetched_rows(aliases, self.est.join_size(frozenset(aliases)))
        cols = self._fragment_columns(aliases)
        source = self.bq.table(aliases[0]).source
        scanned = self._scanned(source.kind, aliases)
        c = self.cost.fragment(source, rows, self.cost.width(cols), len(cols), scanned)
        for a in aliases:  # engine filters on what could not be pushed
            if self.engine_local[a]:
                c += self.cost.k.c_filter * self.est.table_rows(a)
        return c

    def _make_fragment(self, aliases: list[str]) -> Fragment:
        bq = self.bq
        tables = [FragmentTable(a, bq.table(a).table) for a in aliases]
        inside = set(aliases)
        preds = [p for a in aliases for p in self.pushed[a]]
        join_preds: list[ir.Expr] = []
        if len(aliases) > 1:
            join_preds = [e.as_expr() for e in bq.join_edges if {e.left.alias, e.right.alias} <= inside]
            for p in self._residual_inside(inside):
                preds.append(p)
                self.applied_residual.add(id(p))
        return Fragment(f"f{next(self._frag_ids)}", bq.table(aliases[0]).source, tables,
                        self._fragment_columns(aliases), preds, join_preds)

    # ------------------------------------------------------------ operators
    def _build(self, t: PlanTree) -> op.Operator:
        if t.is_leaf:
            aliases = self._fragment_tables(t.mask)
            frag = self._make_fragment(aliases)
            native = self.connectors[frag.source.id].translate(frag)
            leaf = op.FragmentResult(frag, native, frag.columns)
            leaf.est_rows = self._fetched_rows(aliases, t.rows)
            leaf.est_cost = t.cost
            self.leaves.append(leaf)
            node: op.Operator = leaf
            kept = [p for a in aliases for p in self.engine_local[a]]
            if kept:
                node = op.Filter(node, ir.make_and(kept))
                node.est_rows = t.rows
            return node
        left, right = self._build(t.left), self._build(t.right)
        lset, rset = self._set(t.left.mask), self._set(t.right.mask)
        lkeys, rkeys = [], []
        for e in self.bq.join_edges:
            if e.left.alias in lset and e.right.alias in rset:
                lkeys.append(e.left)
                rkeys.append(e.right)
            elif e.right.alias in lset and e.left.alias in rset:
                lkeys.append(e.right)
                rkeys.append(e.left)
        node = op.HashJoin(left, right, lkeys, rkeys, t.build) if lkeys else op.CrossJoin(left, right)
        node.est_rows, node.est_cost = t.rows, t.cost
        joined = lset | rset
        ready = [p for p in self.bq.residual_preds if id(p) not in self.applied_residual and p.aliases() <= joined]
        if ready:
            for p in ready:
                self.applied_residual.add(id(p))
            node = op.Filter(node, ir.make_and(ready))
            node.est_rows = t.rows
        return node

    def _top(self, node: op.Operator) -> op.Operator:
        bq = self.bq
        # residual predicates on single-table plans, or constant predicates
        left = [p for p in bq.residual_preds if id(p) not in self.applied_residual]
        if left:
            node = op.Filter(node, ir.make_and(left))
        rows_in = node.est_rows or 1.0
        if bq.grouped:
            if not self.agg_pushed:
                node = op.HashAggregate(node, bq.group_keys, bq.aggregates)
                node.est_rows = self._group_estimate(rows_in)
            if bq.having is not None:
                node = op.Filter(node, bq.having)
                node.est_rows = max((node.children[0].est_rows or 1) / 3, 1)
        est = node.est_rows
        exprs = [e for _, e in bq.select] + bq.order_extra
        names = [n for n, _ in bq.select] + [f"_order{i}" for i in range(len(bq.order_extra))]
        node = op.Project(node, exprs, names)
        node.est_rows = est
        if bq.distinct:
            node = op.Distinct(node)
            node.est_rows = est
        if bq.order_by:
            node = op.Sort(node, bq.order_by, [names[i] for i, _ in bq.order_by])
            node.est_rows = est
        if bq.limit is not None:
            node = op.Limit(node, bq.limit)
            node.est_rows = min(est or bq.limit, bq.limit)
        if bq.order_extra:
            node = op.Strip(node, len(bq.select))
            node.est_rows = node.children[0].est_rows
        return node


def _all_nodes(t: PlanTree):
    yield t
    if t.left:
        yield from _all_nodes(t.left)
        yield from _all_nodes(t.right)
