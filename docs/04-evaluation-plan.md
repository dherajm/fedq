# 04 — Evaluation Plan

## 1. Questions the evaluation must answer

| # | Hypothesis | Main evidence |
|---|---|---|
| H1 | Source-side filtering and projection cut rows and bytes transferred by orders of magnitude on selective queries | Baseline 1 vs Baseline 2: rows, bytes |
| H2 | Cost-aware join ordering and same-source join pushdown beat pushdown alone on multi-join queries, more so on slow networks | Baseline 2 vs Proposed: time, intermediate sizes, per network profile |
| H3 | DP finds the cheapest plan (under the model); greedy is within a small factor and far faster for many tables | Optimisation time and cost ratio vs number of tables and graph shape |
| H4 | Semi-join / Bloom reduction helps when few large-side rows match and the large side is remote; it hurts when nearly all rows match | Transfer and time vs semi-join selectivity |
| H5 | Parallel fragment execution with LPT/critical-path scheduling reduces wall time vs sequential/FIFO | Makespan vs workers and policy |
| H6 | Histograms improve estimates on skewed data and lead to better plans | q-error and chosen-plan cost, uniform vs skewed |

## 2. Execution strategies compared

| Strategy | Description |
|---|---|
| **Baseline 1 — `baseline_full`** | Fetch every referenced table in full (all columns, all rows); filter, join (in the order written) and aggregate locally |
| **Baseline 2 — `baseline_pushdown`** | Push filters and projections to sources; join locally in the order written |
| **Proposed — `optimized`** | Pushdown + same-source join/aggregate pushdown + cost-based join order (DP/greedy) + hash-join build-side selection + parallel scheduling |
| Proposed + Bloom | As above, with semi-join / Bloom reduction enabled |

Ablations (switch one feature off at a time) show which feature gives which gain.

## 3. Dataset: Ironleaf Hardware (TPC-H derived)

Generated with DuckDB's `tpch` extension (`CALL dbgen(sf=…)`), then rewritten by `bench/dataset.py` into a readable
business: **Ironleaf Hardware**, a wholesaler of door, cabinet and plumbing hardware. All keys, the join graph, row
counts and the distributions of quantities, prices, discounts and dates are TPC-H's; tables and columns get plain
names, filler text becomes realistic names, cities, companies, brands and products (chosen deterministically from
each row's key), codes become words, and dates move forward 28 years (1992–1998 → 2020–2026).

| Source | Tables | Story |
|---|---|---|
| PostgreSQL `fedq_crm_<dataset>` | `regions`, `countries`, `customers`, `suppliers` | CRM / master data |
| MongoDB `fedq_orders_<dataset>` | `orders`, `order_items` (separate collections in v1) | Web shop / order management |
| CSV `data/datasets/<dataset>/csv_catalog` | `products` | Product catalogue export |
| XML `data/datasets/<dataset>/xml_supply` | `product_suppliers` | Supplier price-list feed (`<offer product_id=".." supplier_id="..">`) |

Approximate rows per scale factor (TPC-H name in brackets):

| Table | SF 0.01 | SF 0.1 | SF 1 |
|---|---|---|---|
| order_items (lineitem) | 60 K | 600 K | 6 M |
| orders | 15 K | 150 K | 1.5 M |
| product_suppliers (partsupp) | 8 K | 80 K | 800 K |
| products (part) | 2 K | 20 K | 200 K |
| customers (customer) | 1.5 K | 15 K | 150 K |
| suppliers (supplier) | 100 | 1 K | 10 K |
| countries / regions (nation / region) | 25 / 5 | 25 / 5 | 25 / 5 |

Scale factors: **0.01** (dev and tests), **0.1** (main results), **1** (scaling results; may be limited to the queries that finish in reasonable time under Baseline 1).

**Distributions:** standard TPC-H data is mostly uniform. The **skewed variant** (`load_data.py --skew a`) re-draws each order's customer and each line's product as `1 + ⌊N·u^a⌋`, with u a deterministic hash of the row's key in [0, 1) — a power law (a = 1 is uniform). With a = 3 the top 1 % of products receive 21.5 % of order lines and the top 1 % of customers 21.6 % of orders (measured; uniform: 1.5 % and 3.0 %). Each line's supplier is re-picked from the new product's own suppliers and `gross_amount` recomputed, so every foreign key and the Q9 product–supplier join stay valid (checked: 0 orphan rows). Used for H6 and the hash-join skew experiment.

**Datasets side by side** (decision D17): `sf0.01`, `sf0.1`, `sf1`, `sf0.1-skew3`, … each live in their own PostgreSQL database (`fedq_crm_<id>`), MongoDB database (`fedq_orders_<id>`), CSV/XML folder and oracle under `data/datasets/<id>/`, with a manifest of row counts. Measured load times on the development laptop: SF 0.01 1.8 s, SF 0.1 8.6 s, SF 1 78 s.

**Documented changes from TPC-H** (must appear in the report):
1. Tables split across four systems and renamed (see table above); text values replaced, dates shifted +28 years;
   MongoDB stores dates as BSON `Date` and decimals as `double` (state rounding tolerance).
2. Queries with subqueries (e.g. Q2, Q17, Q20) are excluded or rewritten without subqueries in v1.
3. Skewed variant replaces some foreign-key distributions.
4. No refresh functions; read-only workload.

## 4. Workload

| ID | Base | Tables (sources) | Why it's in the workload |
|---|---|---|---|
| Q1 | TPC-H Q1 | order_items (Mongo) | Single source, aggregation-heavy |
| Q3 | TPC-H Q3 | customers (PG), orders, order_items (Mongo) | Selective filters on both sides, ORDER BY + LIMIT |
| Q5 | TPC-H Q5 | customers, suppliers, countries, regions (PG), orders, order_items (Mongo) | 6 tables, cyclic join graph, same-source joins to push down |
| Q6 | TPC-H Q6 | order_items (Mongo) | Highly selective filter |
| Q8 | TPC-H Q8 | products (CSV), suppliers, customers, countries ×2, regions (PG), orders, order_items (Mongo) | 8 tables across three sources — stress test for DP |
| Q9 | TPC-H Q9 | products (CSV), product_suppliers (XML), suppliers, countries (PG), order_items, orders (Mongo) | All four sources, composite join key |
| Q10 | TPC-H Q10 | customers, countries (PG), orders, order_items (Mongo) | Large group-by output |
| Q11 | TPC-H Q11 | product_suppliers (XML), suppliers, countries (PG) | XML + PG, HAVING |
| Q12 | TPC-H Q12 | orders, order_items (Mongo) | Single source → aggregate pushdown, CASE |
| Q14 | TPC-H Q14 | order_items (Mongo), products (CSV) | Mongo + CSV only, date range |
| Q19 | TPC-H Q19 | order_items (Mongo), products (CSV) | Join key hidden inside OR branches |
| M1 | micro | customers ⋈ orders, filter selectivity swept 0.01%…100% | Pushdown benefit curve (H1) |
| M2 | micro | order_items ⋈ products with controlled match fraction | Semi-join / Bloom (H4) |
| M3 | synthetic | n = 3…14 tables, chain/star/cycle/clique | Optimiser scaling (H3), optimiser only — not executed for large n |
| M4 | micro | single-source GROUP BY on each source | Aggregation pushdown |

## 5. Metrics and how they are measured

| Metric | Measurement |
|---|---|
| Query execution time | Wall clock from request to last row (`time.perf_counter`), split into parse, optimise, fetch, local execution. Reported both with and without the network simulator |
| Network data transferred | Bytes of each batch as it leaves a connector (size of a compact serialisation — the same function for every source and strategy) |
| Rows transferred | Count of rows leaving each connector |
| Intermediate result size | Rows (and bytes) output by each engine operator; report max and sum |
| Memory consumption | Peak traced memory (`tracemalloc`) of the engine process during execution, plus hash-table size accounting |
| Query optimisation time | Time inside the optimiser only; plans considered |
| Query correctness | Result equals the oracle (see §6) — pass/fail per run |
| Estimation quality | q-error per operator = max(est/act, act/est) |

**Protocol:** 1 warm-up run + 5 measured runs per (query, strategy, SF, network profile); report median and IQR. Same machine, other apps closed, machine specs and software versions recorded in each result file. Database caches are warm (stated as a condition).

**Network profiles** (simulator):

| Profile | Latency per round trip | Bandwidth |
|---|---|---|
| `local` | 0 | unlimited (real local timing) |
| `lan` | 1 ms | 1,000 MB/s |
| `wan` | 30 ms | 20 MB/s |
| `mixed` | PG on LAN, Mongo on WAN, CSV on a slow share (50 ms, 10 MB/s) |

## 6. Correctness validation

- **Oracle:** DuckDB loaded with the exact same generated data, running the original SQL.
- Comparison: both results converted to a **multiset of rows** (sorted); numbers compared with relative tolerance 1e-6; for queries with `ORDER BY`, the order of the sort keys is also checked (ties may appear in any order).
- Every strategy × every query × every SF is checked; **any mismatch fails the benchmark run** and is listed in the report.
- Plus in the test suite:
  - property-based tests (Hypothesis): random small tables split across sources + random supported queries → all strategies equal the oracle;
  - every join order the DP considers for small queries executes to the same result.

## 7. Charts to produce (for the report and the Benchmark Lab)

1. Rows & bytes transferred per query, three strategies (log-scale grouped bars) — H1, H2
2. Execution time per query per network profile — H2
3. Pushdown benefit vs filter selectivity (line) — H1
4. Optimisation time vs number of tables, per graph shape, DP vs greedy (log y) — H3
5. Plan cost ratio greedy/DP vs number of tables — H3
6. Transfer and time vs semi-join selectivity, none / exact / Bloom — H4
7. Bloom false-positive rate: theoretical vs observed — A7
8. Makespan vs workers by scheduling policy + example Gantt chart — H5
9. Hash vs sort-merge vs nested-loop join scaling, uniform vs skewed — A4
10. q-error distribution with/without histograms, uniform vs skewed — H6
11. Scaling across SF 0.01 → 0.1 → 1 for the proposed strategy

## 8. Threats to validity (state them in the report)
- One machine; network effects are simulated, not measured over a real WAN.
- The engine is written in Python, so absolute local-processing times are higher than a C++/Java engine; relative comparisons between strategies remain valid because all strategies share the same executor.
- Cardinality estimation assumes independence between predicates; TPC-H has few correlations, real data may have more.
- Warm caches favour sources; consistent across strategies.

## 9. Results (LAN profile, cost model calibrated on SF 0.1)

Produced by one chain of `bench/run.py --dataset <id>` runs; every query × variant result matched the DuckDB oracle of its dataset (66/66 cells on each SF 0.1-and-below dataset, 44/44 on SF 1). SF 0.01, SF 0.1 and the skewed SF 0.1 use 1 warm-up + 3 measured runs (medians); SF 1 uses 1 cold run per cell and only the four main variants, because Baseline 1 alone takes 13 minutes there.

| Result file | Dataset |
|---|---|
| `bench/results/bench_20261215_205705.json` | SF 0.01 (uniform) |
| `bench/results/bench_20261215_205805.json` | SF 0.1 (uniform) |
| `bench/results/bench_20261215_210639.json` | SF 0.1, skew exponent 3 |
| `bench/results/bench_20261215_211639.json` | SF 1 (uniform) |

### 9.1 All variants, SF 0.01 → SF 0.1

Total = sum of the 11 query medians; speed-up and data reduction are geometric means over the queries, relative to Baseline 1.

| Variant | SF 0.01 total | SF 0.01 data | SF 0.01 speed-up | SF 0.1 total | SF 0.1 data | SF 0.1 speed-up | SF 0.1 data reduction |
|---|---|---|---|---|---|---|---|
| Baseline 1: fetch everything | 7.15 s | 79.0 MB | 1.0× | 73.3 s | 789 MB | 1.0× | 1× |
| Baseline 2: filter pushdown | 1.85 s | 12.5 MB | 5.9× | 19.9 s | 125 MB | 6.5× | 13× |
| **Optimised** | **0.49 s** | **1.3 MB** | **16.0×** | **4.27 s** | **13.9 MB** | **22.7×** | **635×** |
| Optimised without semi-joins | 1.33 s | 9.5 MB | 7.6× | 14.6 s | 95.1 MB | 8.2× | 93× |
| Optimised without GROUP BY pushdown | 0.88 s | 4.2 MB | 13.5× | 8.54 s | 43.4 MB | 18.4× | 90× |
| Optimised, greedy join order (GOO) | 0.49 s | 1.3 MB | 16.5× | 4.31 s | 13.9 MB | 22.5× | 635× |

### 9.2 Scaling to SF 1

| Variant | SF 0.01 total | SF 0.1 total | SF 1 total | SF 1 data | SF 1 speed-up | SF 1 data reduction |
|---|---|---|---|---|---|---|
| Baseline 1 | 7.15 s | 73.3 s | 767 s | 7.7 GB | 1.0× | 1× |
| Baseline 2 | 1.85 s | 19.9 s | 210 s | 1.2 GB | 6.2× | 13× |
| **Optimised** | **0.49 s** | **4.27 s** | **70.7 s** | **280 MB** | **15.9×** | **627×** |
| Optimised without semi-joins | 1.33 s | 14.6 s | 149 s | 951 MB | 7.9× | 141× |

### 9.3 Uniform vs skewed (SF 0.1, H6)

| Variant | Uniform total | Uniform data | Uniform speed-up | Skewed total | Skewed data | Skewed speed-up |
|---|---|---|---|---|---|---|
| Baseline 1 | 73.3 s | 789 MB | 1.0× | 75.5 s | 789 MB | 1.0× |
| Baseline 2 | 19.9 s | 125 MB | 6.5× | 19.5 s | 125 MB | 6.7× |
| **Optimised** | **4.27 s** | **13.9 MB** | **22.7×** | **4.56 s** | **15.1 MB** | **21.2×** |
| Optimised without semi-joins | 14.6 s | 95.1 MB | 8.2× | 13.4 s | 95.1 MB | 8.4× |
| Optimised without GROUP BY pushdown | 8.54 s | 43.4 MB | 18.4× | 8.67 s | 44.6 MB | 17.8× |
| Greedy join order | 4.31 s | 13.9 MB | 22.5× | 4.57 s | 15.1 MB | 21.3× |

### 9.4 Observations

- **H1 holds at every scale.** Filter pushdown alone cuts transfer 13× and time ~6×, and the ratio is stable from SF 0.01 to SF 1 because it depends on predicate selectivity, not size.
- **The optimiser's advantage grows from SF 0.01 to SF 0.1** (16× → 23×): fixed per-fetch overheads matter less and the rows saved by semi-joins matter more. Q3 (2.11 s → 0.41 s) and Q5 only keep their semi-joins at SF 0.1 because of the one-step lookahead (doc 03, semi-join decision): the first reduction makes the second fit under the key-list limit.
- **At SF 1 the advantage drops back to 16×, for an identified reason.** Q3 and Q10 run no semi-join: even after the first reduction, the orders key set is far above `SJ_MAX_EXACT_KEYS = 50 000`, and the PostgreSQL/MongoDB sources only take exact key lists (Bloom filters are used for files only). Both queries therefore tie Baseline 2 (Q3 19.6 s vs 22.3 s; Q10 8.4 s vs 9.0 s). Where the reduced key set still fits (Q5, Q8, Q9, Q19) the gains are 3–30× over Baseline 2 (Q8: 34.7 s → 1.14 s). Remedies: ship keys as a temp table / `$lookup` collection, or Bloom-filter the source-side scan (needs a server-side UDF). Left as future work.
- **Remaining SF 1 time is source-side work.** Q1 moves 4 rows but takes 12.9 s, which is MongoDB's own `$group` over 6 M `order_items` documents; the engine cannot make this faster without indexes or pre-aggregation.
- **Skew (H6) costs little.** With about 21 % of orders concentrated on a few popular customers and parts (§3), the optimised plan moves 15.1 MB instead of 13.9 MB (more keys survive the semi-joins) and the speed-up falls only from 22.7× to 21.2×; every result stays correct. Per-operator q-error under skew is not yet reported; that is the remaining H6 evidence.
- **H3: the greedy order (GOO) matches DP on every query at every scale.** The workload's joins have at most 6 tables and mostly chain/star shapes where the greedy choice is optimal; a synthetic many-table experiment is needed to separate them.
- **The optimised plan is never meaningfully slower than Baseline 2**, at worst a tie (Q12 at SF 1: 4.36 s vs 4.05 s with identical plans; one cold run, so within noise).

Calibration on SF 0.1 (`data/calibration.json`): engine operator costs c_build 0.42 µs, c_probe 0.047 µs, c_out 0.17 µs per row; source fits R² 0.984 (PostgreSQL) and 0.977 (MongoDB); mean relative error of fetch-time predictions 15 % (PostgreSQL), 15 % (MongoDB), 10 % (CSV), 3 % (XML).
