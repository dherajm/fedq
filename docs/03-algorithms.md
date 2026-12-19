# 03 — Algorithms (ADSA component)

Each algorithm lives in its own module, has unit tests, a complexity analysis, and at least one experiment that shows its effect. This document is the basis for the ADSA half of the report.

| # | Algorithm / structure | Module | Used for |
|---|---|---|---|
| A1 | Query graph + BFS / union-find | `planner/query_graph.py` | Model joins; test connectivity; avoid cross products |
| A2 | DP join ordering (left-deep and bushy) | `optimizer/dp.py` | Optimal join order (under the cost model) for ≤ ~10 tables |
| A3 | Greedy join ordering (2 variants) | `optimizer/greedy.py` | Fast join order for many tables |
| A4 | Hash join (+ nested-loop and sort-merge for comparison) | `executor/operators/join.py` | Combining fragments |
| A5 | Hash aggregation | `executor/operators/aggregate.py` | GROUP BY in the engine |
| A6 | Binary-heap priority queue + DAG scheduling | `algorithms/heap.py`, `executor/scheduler.py` | Running fragments in parallel |
| A7 | Semi-join reduction with exact key lists or a Bloom filter | `algorithms/bloom.py`, `planner/planner.py` (`_plan_semijoins`), `engine.py` (`_semijoin_hook`) | Cutting data transferred |
| A8 | Equi-depth histograms, MCV lists, reservoir sampling, Duj1 distinct-value estimator | `catalog/stats.py`, `algorithms/reservoir.py` | Selectivity estimation; ANALYZE of multi-million-row tables in bounded memory |

---

## A1. Query graph

- **Nodes:** table references (with local predicates and needed columns).
- **Edges:** equi-join predicates; an edge may carry several column pairs (multi-column key).
- Representation: adjacency sets + **bitmask** per node (`1 << i`), so a set of tables is an int and subset operations are bitwise (`S & T`, `S | T`). This is what makes DP over subsets fast.
- **Connectivity of a subset** `S`: BFS restricted to `S` — O(|S| + edges in S). Precomputed for all subsets when n ≤ 12 (memoised).
- **Disconnected graph** (user forgot a join condition): union-find identifies components; the optimiser plans each component and joins them with a cross product last, and the UI warns.
- Graph shapes used in experiments: **chain**, **star**, **cycle**, **clique** (the shape strongly affects DP cost; see A2).

## A2. Dynamic programming join ordering

**Principle of optimality:** the best plan for joining set `S` is built from the best plans for two disjoint subsets `S1, S2` with `S1 ∪ S2 = S` (under a cost model where cost is additive and independent of how sub-results were produced).

### A2a. Left-deep DP (Selinger-style)
```
best[{t}] = access plan for t                         for every table t
for size = 2..n:
    for each connected subset S with |S| = size:
        for each t in S such that S−{t} is connected and t is adjacent to S−{t}:
            cand = Join(best[S−{t}], t)
            if cost(cand) < cost(best[S]): best[S] = cand
return best[all]
```
- Time **O(n · 2ⁿ)** subset-extensions, space **O(2ⁿ)**.

### A2b. Bushy DP (DPsub over connected subgraphs)
```
for S in subsets in increasing order (as bitmask ints):
    if not connected(S): continue
    for S1 = proper non-empty subsets of S (enumerated by  S1 = (S1 − 1) & S):
        S2 = S − S1
        if S1 < S2 (avoid symmetric duplicates) and connected(S1) and connected(S2) and edge(S1, S2):
            consider Join(best[S1], best[S2])
```
- Time **O(3ⁿ)** in the worst case (each table is in S1, S2, or neither); much less for chain/star graphs because most subsets are disconnected. Report *number of plans considered* per graph shape.
- Bushy plans matter for federation: they let two sources be joined independently and in parallel before the final join.

### Federated twist: source-aware DP
- For any connected subset `S` whose tables all live in **one source** that supports joins (Postgres), add an extra candidate: "push the whole join of S to the source as one fragment", costed with the source's cost params and estimated output size.
- The DP picks it only when it is cheaper than fetching tables separately — so same-source join merging falls out of the algorithm rather than being a hard-coded rule.

### Cost function interface
`cost(plan) = Σ fragment transfer costs + Σ hash join costs` (see system design §2.6). Cardinalities are memoised per subset (the size of `⋈S` doesn't depend on join order), so each candidate's cost is O(1) to compute.

### Validation
- For n ≤ 7, compare DP result with **exhaustive enumeration** of all join trees — must be identical cost.
- Property test: random query graphs and random stats → DP cost ≤ every greedy cost.

## A3. Greedy join ordering

Two variants (both compared to DP):

1. **Greedy-Min-Card (left-deep):** start from the table with smallest filtered cardinality; repeatedly add the adjacent table that gives the smallest intermediate result. **O(n²)**.
2. **GOO — Greedy Operator Ordering (bushy):** keep a set of sub-plans (initially single tables); repeatedly join the connected pair whose result is smallest; stop when one plan remains. **O(n³)** naive, **O(n² log n)** with a heap of candidate pairs.

Experiment: for n = 3…14 on chain/star/cycle/clique graphs, plot **optimisation time** (DP grows exponentially, greedy polynomially) and **plan quality ratio** `cost(greedy)/cost(DP)`. Choose the DP→greedy switch threshold from this data (expected around 10–12 tables).

## A4. Hash join

```
build(B):  for row in B: H[key(row)].append(row)          # dict: key → list of rows
probe(P):  for row in P: for b in H.get(key(row), []): emit(b ⊕ row)
```
- Time **O(|B| + |P| + |out|)** expected; space **O(|B|)**. Build on the smaller estimated input (the optimiser decides; EXPLAIN shows the choice).
- NULL keys never match (SQL semantics) — skipped on both sides.
- Multi-column keys hashed as tuples.
- **Comparison implementations** (for the ADSA experiment only, not used by the optimiser):
  - nested-loop join — O(|R|·|S|)
  - sort-merge join — O(|R| log |R| + |S| log |S| + |out|)
  - Experiment: inputs 10³…10⁶ rows, uniform vs Zipf-skewed keys; plot time and peak memory.
- **Extension:** Grace hash join — partition both inputs by `hash(key) mod P` to disk when the build side exceeds the memory budget, then join partition by partition. O(|B| + |P|) extra I/O.

## A5. Hash aggregation
- One pass: `groups[key] = accumulator state` (SUM, COUNT, MIN, MAX; AVG kept as (sum, count); COUNT DISTINCT keeps a set per group).
- Time O(n), space O(#groups). Comparison: sort-based aggregation O(n log n).

## A6. Priority queue & scheduling

- **Own binary min-heap** (array-based: `push`, `pop`, `peek`, `decrease_key` via position map), tested against Python's `heapq`. O(log n) push/pop.
- **Fragment DAG:** fragments plus dependencies (e.g. a semi-join-reduced fragment waits for the keys from another fragment). Ready set maintained with **Kahn's topological algorithm**; ready fragments go into the heap.
- **Policies** (priority = estimated cost):
  - FIFO (baseline)
  - SJF — shortest job first: minimises average completion time
  - LPT — longest processing time first: good makespan on `k` workers (classic bound ≤ (4/3 − 1/(3k)) × optimal)
  - Critical-path first: priority = longest remaining path in the DAG (best when there are dependencies)
- Experiment: fragments with varied costs on k = 1, 2, 4 workers; measure makespan vs the lower bound `max(Σcost/k, max cost)`; show Gantt charts.

## A7. Bloom filter semi-join (research extension)

**Idea:** when joining a small filtered side `R` with a large side `S` on another source, first fetch `R`, build a Bloom filter of its join keys, and use it to drop rows of `S` that cannot match **before** they cross the network.

- Bit array of `m` bits, `k` hash functions (double hashing: `h_i(x) = h1(x) + i·h2(x) mod m`, with `h1, h2` the two halves of one 128-bit BLAKE2b digest, so answers are the same in every process; `h2` is forced odd).
- False-positive rate `p ≈ (1 − e^(−kn/m))^k`; for target `p`, `m = −n·ln p / (ln 2)²`, `k = (m/n)·ln 2`.
- **No false negatives**, so the join result is unchanged (false positives are removed by the real hash join).

**Decision (cost-based), as implemented** (greedy with one step of lookahead, see 4). For every join edge between two fragments, in both directions (producer → consumer):

1. Estimated keys sent `K = min(NDV(producer column), producer rows)`; fraction of consumer rows kept `f = min(1, K / NDV(consumer column))`. Skip if `f > 0.5`.
2. Technique: file sources (CSV, XML) get a **Bloom filter** (p = 1 %) when `K ≥ 2,000`, else an exact list. PostgreSQL and MongoDB always get an **exact list** (`= ANY(%s)` / `$in`), skipped above 50,000 keys.
3. Gain = (critical path of the fetch DAG now − critical path with this reduction) + engine work saved on the removed rows. The critical path is the longest chain of fetch costs, where a reduced consumer starts when its producer finishes and its cost is re-estimated with the smaller output, the keys sent, and index use on the key column (calibrated cost model, §2.6 of the design).
4. Greedy selection with one step of lookahead: each round re-evaluates every candidate against the plan so far (a producer that is itself reduced sends fewer keys, so a candidate over the key limit can become valid), scores it by max(its own gain, its gain + the best follow-up it enables), and adds the best while the score clears max(2 ms, 5 % of the critical path) — a margin for estimation error. The lookahead matters for chains: in Q3 at SF 0.1, customers → orders saves almost nothing on its own (order_items is the critical path) and orders → order_items alone needs 72,903 keys (over the limit), but together they cut Q3 from 1.66 s to 0.49 s. At most one reduction per consumer, and none that would create a dependency cycle. Cost: O(E²) evaluations per round for E candidate edges — negligible for workload-size queries.

At run time the scheduler treats a chosen semi-join as a DAG edge (Kahn's algorithm, §A6): when the producer's rows arrive, a `before_start` hook collects its distinct non-NULL keys, builds the list or Bloom filter, attaches it to the consumer fragment and re-translates the native query. Dropping only rows whose key has no partner is safe because every join edge is an AND-ed equality of an inner join; NULL keys never match anyway.

**Where the Bloom filter is evaluated — an honest limitation:** PostgreSQL and MongoDB have no built-in way to test membership in a client-supplied Bloom filter, so FedQ sends them exact key lists only. The Bloom filter is used for file sources, whose connector reads the file next to the data (it models a source-side agent): rows are tested **before** they are counted as transferred. A stretch goal is true Postgres-side evaluation with a SQL expression (`get_bit(bloom, (hash(key) % m))` using a hash function both sides can compute).

**Aggregate pushdown (same section of the planner, `_push_aggregate`).** When the whole query runs as one fragment (no engine-side join or filter above it), the GROUP BY is sent to the source: PostgreSQL `GROUP BY` (text `MIN`/`MAX` with `COLLATE "C"` to match byte ordering; integer `SUM` cast back to `bigint`), MongoDB `$group` (SQL NULL rules: `COUNT(x)` counts non-NULLs, `SUM` over only NULLs returns NULL, a global aggregate over no rows still returns one row), and for files the connector runs FedQ's own hash aggregation while reading. The fragment then returns rows laid out exactly like the engine's `HashAggregate`, so HAVING, ORDER BY and the SELECT list work unchanged.

Experiment: vary semi-join selectivity (fraction of large-side rows that match: 0.1%…100%) and measure rows/bytes transferred and total time for none / exact / Bloom; plot observed vs theoretical false-positive rate for several `m/n`.

## A8. Statistics: equi-depth histograms, sampling, distinct values
- ANALYZE streams the whole table once through the connector. Row count, NULL counts and min/max are exact (min/max are kept per column while streaming).
- Everything else comes from a uniform sample of at most 100,000 rows, kept with **reservoir sampling** (Vitter's Algorithm R, `algorithms/reservoir.py`): the first k rows fill the reservoir; row i ≥ k replaces a random slot with probability k/(i+1). O(k) memory, O(1) per row, every row sampled with probability k/n. At SF 1 this keeps 100k of 6M `order_items` rows in memory instead of all 90M values.
- **Distinct values** from the sample with the Haas–Stokes **Duj1** estimator (also used by PostgreSQL): D = n·d / (n − f1 + f1·n/N), n = sampled non-null values, d = distinct in the sample, f1 = values seen once, N = non-null rows. A sample that is all-distinct is taken as unique (D = N). Exact when the table fits in the sample.
- **Histograms:** built from the sorted sample: B = 20 buckets each holding ≈ N/B rows; the end points are replaced by the exact min/max.
- Range selectivity = full buckets covered + linear interpolation inside partial buckets. O(log B) per lookup with binary search.
- Experiment: estimation error (q-error = max(est/act, act/est)) with vs without histograms on uniform vs skewed data, and the effect on chosen plans.

---

## Complexity summary (for the report)

| Component | Time | Space |
|---|---|---|
| Left-deep DP | O(n · 2ⁿ) | O(2ⁿ) |
| Bushy DP (worst case, clique) | O(3ⁿ) | O(2ⁿ) |
| Greedy-Min-Card | O(n²) | O(n) |
| GOO | O(n³) (O(n² log n) with heap) | O(n²) |
| Hash join | O(\|B\| + \|P\| + \|out\|) | O(\|B\|) |
| Nested-loop join | O(\|R\| · \|S\|) | O(1) extra |
| Sort-merge join | O(\|R\| log \|R\| + \|S\| log \|S\|) | O(\|R\| + \|S\|) |
| Hash aggregate | O(n) | O(groups) |
| Heap push / pop | O(log n) | O(n) |
| Kahn's topological order | O(V + E) | O(V) |
| Bloom insert / lookup | O(k) | m bits |
| Histogram lookup | O(log B) | O(B) |
