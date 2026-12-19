# 06 — Implementation Plan

**Solo project, no fixed schedule.** Work goes in the order below; each milestone depends on the ones before it and ends with something that runs and can be demonstrated. Finish a release completely (tests and correctness harness green) before starting the next, so there is always a working, presentable version.

## Overview

| Release | Milestones | Result |
|---|---|---|
| M0 Setup | M0 | Repo, tooling, databases running, TPC-H SF 0.01 loaded into all three sources, oracle working |
| **R1 MVP** | M1–M4 | Query PostgreSQL + MongoDB + CSV with one SQL query; baselines 1 & 2; correctness harness; basic UI |
| **R2 Main release** | M5–M9 | Stats, cost model, DP + greedy join ordering, source-aware pushdown, scheduler, network simulator, EXPLAIN, rich UI, benchmarks |
| **R3 Research extension** | M10–M12 | Bloom/semi-join, chosen extensions, full experiments |
| Wrap-up | — | Final results, report, demo script, polish |

The brief's MVP mentions two databases; since CSV is the simplest connector, all three are in the MVP.

---

## M0 — Setup

- [ ] Repo layout as in system design §5; `git init`; `.gitignore` (data, `.env`, catalogue DB)
- [ ] Python env (uv, Python 3.12/3.13), deps: fastapi, uvicorn, sqlglot, psycopg[binary], pymongo, duckdb, pydantic, pytest, hypothesis, ruff
- [ ] Frontend: Vite + React + TS + Tailwind + shadcn/ui skeleton
- [ ] Install/start PostgreSQL and MongoDB ([08-dev-setup.md](08-dev-setup.md)); read-only DB users
- [ ] `bench/tpch_gen.py`: DuckDB `dbgen(sf)` → Parquet/CSV in `data/sf{X}/`
- [ ] `bench/split_load.py`: load PG tables, Mongo collections (dates as `Date`), copy CSVs; create primary-key indexes
- [ ] `bench/oracle.py`: DuckDB DB with all tables; run SQL → result
- [ ] Makefile / `justfile` targets: `setup`, `load sf=0.01`, `test`, `dev`

**Done when:** `make load sf=0.01` populates all three sources and the oracle returns the TPC-H Q3 answer.

## R1 — MVP

### M1 — Connectors & catalogue
- [ ] `Connector` interface, `Capabilities`, `Batch` type
- [ ] PostgreSQL: discover (information_schema), full scan, execute generated SQL with params, cancel
- [ ] MongoDB: discover via sampling + type inference, flatten nested paths, full scan, execute pipeline
- [ ] CSV: folder discovery, type inference, streaming batched scan
- [ ] SQLite catalogue store; global-table name registry with conflict detection
- [ ] API: sources CRUD, test connection, discover, catalogue read, table preview
- **Done when:** all 8 TPC-H tables appear in `GET /api/catalog` with correct types; previews work.

### M2 — Parse, bind, execute (Baseline 1)
- [ ] sqlglot wrapper; binder (resolve tables/columns, `*` expansion, ambiguity, type checks); unsupported-feature errors
- [ ] Predicate classification; query graph (A1)
- [ ] Expression evaluator (compiled to Python closures over row tuples)
- [ ] Operators: SourceScan, Filter, Project, HashJoin (A4), HashAggregate (A5), Sort, Limit, Distinct
- [ ] `baseline_full` strategy end to end
- **Done when:** the brief's example query returns `Ravi | 7000` on the sample data; Q3, Q5, Q10, Q12, Q14 match the oracle at SF 0.01.

### M3 — Pushdown (Baseline 2) & correctness harness
- [ ] Plan fragment model; PostgreSQL SQL generator (filters, projections, params); Mongo `$match`/`$project` generator; CSV in-connector filter/projection
- [ ] `baseline_pushdown` strategy
- [ ] Metrics: rows/bytes per fragment, per-operator stats, timings
- [ ] Correctness harness: run workload × strategies, compare to oracle (multiset + tolerance + order check)
- [ ] Hypothesis property tests on tiny random datasets
- **Done when:** both baselines pass the harness on the full workload at SF 0.01; logs show reduced rows for Baseline 2.

### M4 — UI v1 + MVP demo
- [ ] App shell, routing, theme, source colours
- [ ] Sources page + add-source wizard; catalogue explorer (columns, preview)
- [ ] Workspace: Monaco editor, strategy selector, run, results grid, fragments tab, export
- [ ] History page (query log)
- **MVP demo:** register three sources from the UI, run a cross-source query, compare rows transferred between Baseline 1 and 2.

## R2 — Main release

### M5 — Statistics & cost model
- [ ] ANALYZE per connector (PG: can use `pg_stats` + exact counts; Mongo: aggregation for NDV/min/max; CSV: full scan); equi-depth histograms (A8)
- [ ] Cardinality estimator; unit tests against hand-computed cases
- [x] Cost model + `bench/calibrate.py` to fit `c_build`, `c_probe`, `c_out`, `c_agg`, `c_group`, `c_filter` and per-source overhead / scan / row / value costs
- [ ] UI: statistics tab with histograms
- **Done when:** EXPLAIN shows estimates; median q-error on workload leaf fragments < 2 on uniform data.

### M6 — Join ordering
- [ ] Left-deep DP and bushy DP (A2), with source-aware same-source join candidates
- [ ] Greedy-Min-Card and GOO (A3)
- [ ] Exhaustive enumerator for validation (n ≤ 7); property tests DP ≤ greedy
- [x] Single-source aggregate pushdown (PostgreSQL GROUP BY, MongoDB `$group`, files in the connector)
- [ ] `optimized` strategy
- **Done when:** optimised strategy passes the harness; Q5 pushes the customer–nation–region–supplier joins to Postgres.

### M7 — Scheduler, network simulator, EXPLAIN
- [ ] Own binary heap (A6) with tests vs `heapq`; fragment DAG + Kahn's; policies FIFO/SJF/LPT/critical-path; thread-pool workers
- [ ] Network simulator per source + profiles
- [ ] EXPLAIN / EXPLAIN ANALYZE JSON (est vs actual, timeline); timeouts and cancellation; memory budget checks
- [ ] WebSocket progress events
- **Done when:** parallel execution reduces Q9 wall time under the `wan` profile; EXPLAIN ANALYZE JSON matches the documented shape.

### M8 — UI v2
- [ ] Plan visualiser (React Flow), native-query panels, est vs actual
- [ ] Timeline (Gantt), Optimiser tab (query graph, algorithm stats)
- [ ] Compare view; capabilities matrix on source detail; global schema graph
- [ ] Settings page (network profiles, budget, thresholds)

### M9 — Benchmarks v1
- [x] Load SF 0.1 and SF 1; power-law-skewed variant (`--skew`), datasets side by side with a switcher
- [x] `bench/run.py` (command-line options → results JSON with environment); `bench/report.py` → charts still to do
- [x] Benchmark Lab UI (configure, progress, charts, export)
- [ ] First full run of H1–H3, H5
- **Done when:** one command reproduces all R2 charts; zero correctness failures.

## R3 — Research extension

### M10 — Semi-join & Bloom filter (A7)
- [x] Bloom filter module (FPR test in `tests/test_pushdown.py`); FPR-vs-m/n experiment still to do
- [x] Exact semi-join pushdown (`= ANY` / `$in`); Bloom in file connectors; cost-based choice; DAG dependencies in scheduler
- [ ] Experiment H4 (M2 micro-benchmark)

### M11 — Pick 1–2 extensions (decide once R2 is done)
| Extension | Effort | Value |
|---|---|---|
| DP table explorer / step-through in UI | M | High for viva/teaching |
| Join-algorithm comparison experiment (nested-loop, sort-merge vs hash) | S | High for ADSA |
| Grace hash join with spill | M | Shows memory-bounded execution |
| Eager (pre-join) aggregation pushdown | M–L | Strong ADBMS research angle |
| Result/fragment caching | M | Practical, easy to measure |
| Mongo embedded `lineitems` in orders + `$unwind` mapping | M | Realistic schema integration |
| Outer joins / simple subqueries | L | Wider SQL coverage |

### M12 — Final experiments
- [ ] All experiments H1–H6 at final settings, 5 reps; ablation study; histogram experiment
- [ ] Freeze code; tag release

## Wrap-up
- [ ] Report (structure below), README, architecture diagrams, demo script and backup recording
- [ ] Final UI polish, demo dataset preloaded

---

## Testing strategy

| Level | What | Tool |
|---|---|---|
| Unit | Each algorithm (heap, bloom, DP, greedy, hash join, histograms, estimator), SQL generators (golden files for generated SQL/pipelines), binder errors | pytest |
| Property | Random data + random queries → all strategies = oracle; DP = exhaustive for small n; Bloom has no false negatives | hypothesis |
| Integration | Real PG/Mongo/CSV with SF 0.01; full workload × strategies | pytest markers `-m integration` |
| API | FastAPI TestClient for every route | pytest |
| Frontend | Component tests for plan/compare views; one Playwright smoke test (add source → run query) | vitest, Playwright |
| Performance regression | Benchmark harness on SF 0.01 with fixed seeds, alert if rows transferred change unexpectedly | bench scripts |

**Definition of done (every task):** tests written and passing, ruff clean, correctness harness green, docs updated if behaviour changed.

## Report outline (suggested)
1. Introduction & motivation
2. Background: federated vs distributed databases; mediator/wrapper architecture; related systems (Garlic, Presto/Trino, PostgreSQL FDW, Apache Calcite)
3. System design (ADBMS): catalogue, schema mapping, decomposition, pushdown, execution
4. Algorithms (ADSA): query graph, DP, greedy, hash join, scheduling, Bloom filters — with complexity analysis
5. Implementation
6. Evaluation: setup, workload and its changes from TPC-H, results H1–H6, ablations, correctness
7. Threats to validity, limitations
8. Conclusion & future work
