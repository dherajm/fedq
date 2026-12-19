import heapq
import itertools
import random

from hypothesis import given, settings
from hypothesis import strategies as st

from fedq.algorithms.heap import BinaryHeap
from fedq.optimizer.joinorder import ALGORITHMS, JoinProblem, PlanTree, solve


# ---------------------------------------------------------------- heap
@given(st.lists(st.integers(-1000, 1000), max_size=200))
def test_heap_matches_heapq(values):
    h = BinaryHeap()
    for i, v in enumerate(values):
        h.push(i, v)
    out = [h.pop()[1] for _ in range(len(values))]
    ref = list(values)
    heapq.heapify(ref)
    assert out == [heapq.heappop(ref) for _ in range(len(values))]


def test_heap_decrease_key_and_fifo_ties():
    h = BinaryHeap()
    for name, p in [("a", 5), ("b", 3), ("c", 5), ("d", 9)]:
        h.push(name, p)
    h.decrease_key("d", 1)
    assert [h.pop()[0] for _ in range(4)] == ["d", "b", "a", "c"]  # equal priorities keep insertion order


# ---------------------------------------------------------------- join ordering
def random_problem(n: int, shape: str, seed: int, merge_pairs: bool = False) -> JoinProblem:
    rnd = random.Random(seed)
    adj = [0] * n

    def link(i, j):
        adj[i] |= 1 << j
        adj[j] |= 1 << i

    if shape == "chain":
        for i in range(n - 1):
            link(i, i + 1)
    elif shape == "star":
        for i in range(1, n):
            link(0, i)
    elif shape == "cycle":
        for i in range(n):
            link(i, (i + 1) % n)
    else:  # clique
        for i, j in itertools.combinations(range(n), 2):
            link(i, j)
    rows = [rnd.choice([10, 100, 1000, 10_000, 100_000]) for _ in range(n)]
    sel = {}
    for i in range(n):
        for j in range(n):
            if adj[i] >> j & 1 and (j, i) not in sel:
                sel[(i, j)] = 1.0 / max(rows[i], rows[j]) * rnd.choice([0.5, 1, 2])

    def join_rows(mask):
        r = 1.0
        for i in range(n):
            if mask >> i & 1:
                r *= rows[i]
        for (i, j), s in sel.items():
            if mask >> i & 1 and mask >> j & 1:
                r *= s
        return max(r, 1.0)

    def leaf_cost(mask):
        if mask & (mask - 1) and not merge_pairs:
            return None
        return 1.0 + join_rows(mask) * 0.01

    return JoinProblem(n=n, names=[f"t{i}" for i in range(n)], adj=adj, join_rows=join_rows,
                       leaf_cost=leaf_cost, join_cost=lambda b, p, o: 0.001 * b + 0.0005 * p + 0.0005 * o)


def exhaustive(p: JoinProblem) -> float:
    """Best cost over every bushy tree without cross products (brute force, small n only)."""
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def best(mask: int) -> PlanTree | None:
        if mask & (mask - 1) == 0:
            return p.leaf(mask)
        if not p.connected(mask):
            return None
        cands = []
        leaf = p.leaf(mask)
        if leaf:
            cands.append(leaf)
        sub = (mask - 1) & mask
        while sub:
            other = mask ^ sub
            a, b = best(sub), best(other)
            if a and b and p.neighbours(sub) & other:
                cands.append(p.join(a, b))
            sub = (sub - 1) & mask
        return min(cands, key=lambda t: t.cost) if cands else None

    return best((1 << p.n) - 1).cost


@settings(max_examples=40, deadline=None)
@given(n=st.integers(2, 6), shape=st.sampled_from(["chain", "star", "cycle", "clique"]), seed=st.integers(0, 10**6),
       merge=st.booleans())
def test_dp_bushy_is_optimal_and_beats_heuristics(n, shape, seed, merge):
    p = random_problem(n, shape, seed, merge)
    dp, _ = solve(p, "dp_bushy")
    assert abs(dp.cost - exhaustive(random_problem(n, shape, seed, merge))) < 1e-6 * max(dp.cost, 1)
    for algo in ("dp_left", "greedy_card", "goo", "written"):
        other, _ = solve(random_problem(n, shape, seed, merge), algo)
        assert dp.cost <= other.cost + 1e-9, algo
        assert other.mask == (1 << n) - 1


@settings(max_examples=30, deadline=None)
@given(n=st.integers(2, 7), shape=st.sampled_from(["chain", "star", "clique"]), seed=st.integers(0, 10**6))
def test_dp_left_beats_left_deep_greedy(n, shape, seed):
    dl, _ = solve(random_problem(n, shape, seed), "dp_left")
    gc, _ = solve(random_problem(n, shape, seed), "greedy_card")
    assert dl.cost <= gc.cost + 1e-9


def test_plans_considered_grows_with_shape():
    chain = solve(random_problem(10, "chain", 1), "dp_bushy")[1]["plans_considered"]
    clique = solve(random_problem(10, "clique", 1), "dp_bushy")[1]["plans_considered"]
    assert chain < clique


def test_disconnected_graph_uses_cross_product():
    p = random_problem(4, "chain", 3)
    p.adj = [0b0010, 0b0001, 0b1000, 0b0100]  # {0,1} and {2,3}
    tree, info = solve(p, "dp_bushy")
    assert info["components"] == 2
    assert tree.mask == 0b1111 and tree.cross


def test_all_algorithms_registered():
    assert set(ALGORITHMS) == {"written", "dp_left", "dp_bushy", "greedy_card", "goo"}


# ---------------------------------------------------------------- reservoir sampling, Duj1
def test_reservoir_is_uniform():
    from fedq.algorithms.reservoir import Reservoir

    hits = [0] * 100
    for seed in range(2000):
        r = Reservoir(10, seed=seed)
        r.extend(range(100))
        assert len(r) == 10 and r.seen == 100 and not r.complete
        for x in r.items:
            hits[x] += 1
    # each item should be kept with probability 10/100: ~200 times out of 2000
    assert min(hits) > 140 and max(hits) < 260


def test_duj1_estimates_distinct_values_from_a_sample():
    import random as _r

    from fedq.catalog.stats import duj1

    rng = _r.Random(3)
    population = [rng.randrange(20_000) for _ in range(500_000)]  # ~20,000 distinct
    true = len(set(population))
    est = duj1(rng.sample(population, 50_000), len(population))
    assert abs(est - true) / true < 0.1
    assert duj1(list(range(1000)), 10**6) == 10**6  # all distinct in sample -> unique
    assert duj1([1, 2, 2, 3], 4) == 3  # complete sample -> exact
