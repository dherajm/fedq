"""Join ordering over the query graph (docs/03-algorithms.md A1–A3).

Tables are numbered 0..n-1 and a set of tables is an int bitmask, so subset
operations are bitwise. Every algorithm returns a PlanTree whose leaves are
fragments (one table, or several same-source tables joined at the source).

  written      left-deep in FROM order (the baselines)
  dp_left      Selinger-style DP over left-deep trees      O(n · 2^n)
  dp_bushy     DPsub over connected subgraphs              O(3^n) worst case
  greedy_card  left-deep, add the table giving the smallest result   O(n^2)
  goo          Greedy Operator Ordering (bushy)            O(n^3)
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class PlanTree:
    mask: int
    rows: float
    cost: float
    left: PlanTree | None = None
    right: PlanTree | None = None
    build: str = "right"  # which input of a join is hashed
    cross: bool = False

    @property
    def is_leaf(self) -> bool:
        return self.left is None

    def leaves(self) -> list[PlanTree]:
        if self.is_leaf:
            return [self]
        return self.left.leaves() + self.right.leaves()

    def shape(self, names: list[str]) -> str:
        if self.is_leaf:
            members = [names[i] for i in range(len(names)) if self.mask >> i & 1]
            return members[0] if len(members) == 1 else "[" + " ⋈ ".join(members) + "]@source"
        return f"({self.left.shape(names)} ⋈ {self.right.shape(names)})"


@dataclass
class JoinProblem:
    n: int
    names: list[str]
    adj: list[int]  # adj[i] = bitmask of tables joined to table i
    join_rows: Callable[[int], float]  # estimated rows of the join of a subset
    leaf_cost: Callable[[int], float | None]  # cost of fetching a subset as one fragment; None if impossible
    join_cost: Callable[[float, float, float], float]  # (build rows, probe rows, out rows) -> cost
    build_policy: str = "smaller"  # smaller | right
    stats: dict = field(default_factory=lambda: {"plans_considered": 0})

    def neighbours(self, mask: int) -> int:
        out = 0
        m = mask
        while m:
            low = m & -m
            out |= self.adj[low.bit_length() - 1]
            m ^= low
        return out & ~mask

    def connected(self, mask: int, _memo: dict | None = None) -> bool:
        memo = self.__dict__.setdefault("_conn", {})
        if mask in memo:
            return memo[mask]
        start = mask & -mask
        seen = start
        frontier = start
        while frontier:  # BFS restricted to mask
            low = frontier & -frontier
            frontier ^= low
            nxt = self.adj[low.bit_length() - 1] & mask & ~seen
            seen |= nxt
            frontier |= nxt
        memo[mask] = seen == mask
        return memo[mask]

    def leaf(self, mask: int) -> PlanTree | None:
        c = self.leaf_cost(mask)
        if c is None:
            return None
        self.stats["plans_considered"] += 1
        return PlanTree(mask, self.join_rows(mask), c)

    def join(self, a: PlanTree, b: PlanTree) -> PlanTree:
        """Join two sub-plans; `b` is the right input."""
        self.stats["plans_considered"] += 1
        mask = a.mask | b.mask
        out = self.join_rows(mask)
        cross = not (self.neighbours(a.mask) & b.mask)
        if self.build_policy == "smaller" and a.rows < b.rows:
            build = "left"
            jc = self.join_cost(a.rows, b.rows, out)
        else:
            build = "right"
            jc = self.join_cost(b.rows, a.rows, out)
        if cross:
            jc += self.join_cost(0, 0, a.rows * b.rows)
        return PlanTree(mask, out, a.cost + b.cost + jc, a, b, build, cross)


def _bits(mask: int):
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


def _better(cur: PlanTree | None, cand: PlanTree | None) -> PlanTree | None:
    if cand is None:
        return cur
    if cur is None or cand.cost < cur.cost:
        return cand
    return cur


def written(p: JoinProblem) -> PlanTree:
    """Left-deep in FROM order; skips ahead only to avoid a cross product."""
    remaining = list(range(p.n))
    first = remaining.pop(0)
    tree = p.leaf(1 << first)
    while remaining:
        nxt = next((i for i in remaining if p.adj[i] & tree.mask), remaining[0])
        remaining.remove(nxt)
        tree = p.join(tree, p.leaf(1 << nxt))
    return tree


def dp_left(p: JoinProblem) -> PlanTree:
    best: dict[int, PlanTree] = {}
    for i in range(p.n):
        best[1 << i] = p.leaf(1 << i)
    full = (1 << p.n) - 1
    for mask in range(1, full + 1):
        if mask in best or not p.connected(mask):
            continue
        cur = p.leaf(mask)  # whole subset pushed to one source, if possible
        for t in _bits(mask):
            rest = mask ^ (1 << t)
            if rest in best and p.adj[t] & rest:
                cur = _better(cur, p.join(best[rest], best[1 << t]))
        if cur is not None:
            best[mask] = cur
    return best[full]


def dp_bushy(p: JoinProblem) -> PlanTree:
    best: dict[int, PlanTree] = {}
    for i in range(p.n):
        best[1 << i] = p.leaf(1 << i)
    full = (1 << p.n) - 1
    for mask in range(1, full + 1):
        if mask in best or not p.connected(mask):
            continue
        cur = p.leaf(mask)
        s1 = (mask - 1) & mask
        while s1:
            s2 = mask ^ s1
            if s1 < s2 and s1 in best and s2 in best and p.neighbours(s1) & s2:
                cur = _better(cur, p.join(best[s1], best[s2]))
            s1 = (s1 - 1) & mask
        if cur is not None:
            best[mask] = cur
    return best[full]


def greedy_card(p: JoinProblem) -> PlanTree:
    start = min(range(p.n), key=lambda i: p.join_rows(1 << i))
    tree = p.leaf(1 << start)
    left = set(range(p.n)) - {start}
    while left:
        cands = [i for i in left if p.adj[i] & tree.mask] or list(left)
        nxt = min(cands, key=lambda i: p.join_rows(tree.mask | (1 << i)))
        left.remove(nxt)
        tree = p.join(tree, p.leaf(1 << nxt))
    return tree


def goo(p: JoinProblem) -> PlanTree:
    plans = [p.leaf(1 << i) for i in range(p.n)]
    while len(plans) > 1:
        best_pair = None
        best_key = None
        for i in range(len(plans)):
            for j in range(i + 1, len(plans)):
                a, b = plans[i], plans[j]
                connected = bool(p.neighbours(a.mask) & b.mask)
                key = (not connected, p.join_rows(a.mask | b.mask))
                if best_key is None or key < best_key:
                    best_key, best_pair = key, (i, j)
        i, j = best_pair
        a, b = plans[i], plans[j]
        merged = _better(p.join(a, b), p.leaf(a.mask | b.mask) if p.connected(a.mask | b.mask) else None)
        plans = [x for k, x in enumerate(plans) if k not in (i, j)] + [merged]
    return plans[0]


ALGORITHMS = {"written": written, "dp_left": dp_left, "dp_bushy": dp_bushy, "greedy_card": greedy_card, "goo": goo}


def components(p: JoinProblem) -> list[int]:
    seen = 0
    comps = []
    for i in range(p.n):
        if seen >> i & 1:
            continue
        comp = 1 << i
        frontier = comp
        while frontier:
            low = frontier & -frontier
            frontier ^= low
            nxt = p.adj[low.bit_length() - 1] & ~comp
            comp |= nxt
            frontier |= nxt
        seen |= comp
        comps.append(comp)
    return comps


def solve(p: JoinProblem, algorithm: str) -> tuple[PlanTree, dict]:
    """Run an algorithm; disconnected query graphs are solved per component and cross-joined last."""
    t0 = time.perf_counter()
    fn = ALGORITHMS[algorithm]
    comps = components(p)
    if algorithm == "written" or len(comps) == 1:
        tree = fn(p)
    else:
        sub_trees = []
        for comp in comps:
            idx = list(_bits(comp))
            remap = {old: new for new, old in enumerate(idx)}

            def to_global(m: int, idx=idx) -> int:
                out = 0
                for b in _bits(m):
                    out |= 1 << idx[b]
                return out

            def to_local(m: int, remap=remap) -> int:
                out = 0
                for b in _bits(m):
                    out |= 1 << remap[b]
                return out

            sp = JoinProblem(
                n=len(idx), names=[p.names[i] for i in idx], adj=[to_local(p.adj[i] & comp) for i in idx],
                join_rows=lambda m, g=to_global: p.join_rows(g(m)),
                leaf_cost=lambda m, g=to_global: p.leaf_cost(g(m)),
                join_cost=p.join_cost, build_policy=p.build_policy, stats=p.stats,
            )
            sub = fn(sp)
            sub_trees.append(_relabel(sub, to_global))
        sub_trees.sort(key=lambda t: t.rows)
        tree = sub_trees[0]
        for t in sub_trees[1:]:
            tree = p.join(tree, t)
    info = {"algorithm": algorithm, "time_ms": round((time.perf_counter() - t0) * 1000, 3),
            "plans_considered": p.stats["plans_considered"], "tables": p.n,
            "components": len(comps), "estimated_cost": round(tree.cost, 3), "shape": tree.shape(p.names)}
    return tree, info


def _relabel(t: PlanTree, to_global) -> PlanTree:
    return PlanTree(to_global(t.mask), t.rows, t.cost,
                    _relabel(t.left, to_global) if t.left else None,
                    _relabel(t.right, to_global) if t.right else None, t.build, t.cross)
