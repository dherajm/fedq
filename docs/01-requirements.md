# 01 — Requirements & Scope

## 1. Goals

1. One SQL interface over PostgreSQL, MongoDB, CSV and XML, with no permanent copying of data into a central store.
2. Push as much work as possible to the sources and move as little data as possible.
3. Choose join orders with a cost model, using DP and greedy algorithms.
4. Prove correctness: every strategy returns the same result as a trusted reference.
5. Measure and explain: every query can be inspected (plan, per-source subqueries, rows moved, timings).
6. A polished web UI for exploring sources, writing queries, viewing plans and running benchmarks.

## 2. Users

| User | Needs |
|---|---|
| Analyst | Write SQL across sources, see results, export them |
| Data admin | Register sources, check health, inspect schemas and statistics, map schemas |
| Evaluator / examiner | See *why* a plan was chosen, compare strategies, check correctness |
| Researcher (you) | Run repeatable benchmarks, collect metrics, produce charts for the report |

## 3. Functional requirements

### FR-1 Source management
- FR-1.1 Register a source: type (`postgres`, `mongodb`, `csv`), name, connection details (or a file / folder for CSV).
- FR-1.2 Test the connection before saving; show a clear error message on failure.
- FR-1.3 List, edit, disable and remove sources. Show health (reachable, latency).
- FR-1.4 Each connector declares its **capabilities** (what it can push down). See §2 of the system design.
- FR-1.5 Secrets (passwords) are stored outside the catalogue file (environment variables or a local `.env`) and are never returned by the API.

### FR-2 Metadata catalogue & schema
- FR-2.1 Discover tables/collections/files and their columns automatically.
- FR-2.2 MongoDB: infer a relational schema by sampling documents (field names, types, how often each field is present, nested fields flattened as `address.city`).
- FR-2.3 CSV: infer column types from a sample (int, float, date, bool, text) with manual override.
- FR-2.4 **Global schema**: each source table is exposed as a global table name (`customers`), with optional column renames and type casts (**schema mapping**).
- FR-2.5 Table names must be unique in the global schema; conflicts are reported at registration.
- FR-2.6 `ANALYZE`: collect statistics per table: row count, average row width, per column: distinct count (NDV), null fraction, min/max, and an equi-depth histogram for numeric/date columns. Stored with a timestamp.

### FR-3 Query processing
- FR-3.1 Parse SQL and report syntax errors with position.
- FR-3.2 Bind and validate: unknown table/column, ambiguous column, type mismatches, unsupported features → clear error.
- FR-3.3 Decompose the query into per-source fragments.
- FR-3.4 Push down to each source whatever it supports: filters, projections, joins between tables **in the same source**, aggregates (when safe), `ORDER BY`/`LIMIT` (when safe).
- FR-3.5 Join fragments in the engine using hash joins, in an order chosen by the optimiser.
- FR-3.6 Do the remaining aggregation, `HAVING`, sorting and `LIMIT` in the engine.
- FR-3.7 Execution strategies selectable per query: `baseline_full`, `baseline_pushdown`, `optimized` (+ toggles for Bloom filter, parallelism).
- FR-3.8 `EXPLAIN` (plan with estimates, no execution) and `EXPLAIN ANALYZE` (plan with estimated vs actual rows and timings).
- FR-3.9 Query timeout and cancellation.
- FR-3.10 Memory budget for the engine; fail clearly (or spill, as an extension) when exceeded.

### FR-4 Supported SQL subset (v1)

```sql
SELECT [DISTINCT] expr [AS alias], ...
FROM t1 [alias] [ [INNER] JOIN t2 [alias] ON equi-condition ... ] | FROM t1, t2 WHERE ...
[WHERE  boolean expression]
[GROUP BY expr, ...]
[HAVING boolean expression]
[ORDER BY expr [ASC|DESC], ...]
[LIMIT n]
```

- Expressions: column refs, literals (int, float, string, date), `+ - * /`, comparison `= <> < <= > >=`, `AND OR NOT`, `IN (list)`, `BETWEEN`, `LIKE`, `IS [NOT] NULL`, `CASE WHEN` (engine-side only), `EXTRACT(YEAR | MONTH | DAY FROM d)`, `ROUND(x, n)`, `UPPER`, `LOWER`, `LENGTH`, `SUBSTRING`, `COALESCE`.
- Aggregates: `COUNT(*)`, `COUNT(x)`, `COUNT(DISTINCT x)`, `SUM`, `AVG`, `MIN`, `MAX`.
- Joins: inner equi-joins (single and multi-column keys), any join graph shape (chain, star, cycle).

**Out of scope for v1** (stretch goals, listed in the implementation plan): outer joins, subqueries/CTEs, `UNION`, window functions, non-equi joins, writes (`INSERT/UPDATE/DELETE`), transactions across sources.

### FR-5 Results & history
- FR-5.1 Results returned in pages; full result exportable as CSV/JSON.
- FR-5.2 Every query is logged: text, strategy, plan, per-source subqueries sent, rows/bytes per source, time per phase, status, error.
- FR-5.3 Saved queries (name + SQL), including the benchmark workload.

### FR-6 Benchmarking
- FR-6.1 Load a TPC-H-derived dataset (Ironleaf Hardware) at chosen scale factors split across the four sources.
- FR-6.2 Run a workload × strategies × scale factors × N repetitions.
- FR-6.3 Check each run's result against the reference oracle; any mismatch fails the run.
- FR-6.4 Store results; show charts; export CSV for the report.

### FR-8 English questions
- FR-8.1 The user can type a question in English; a local model (no paid API) proposes one SQL query.
- FR-8.2 The proposal is checked against the catalogue before it is shown; invalid SQL is repaired once automatically.
- FR-8.3 Nothing runs until the user approves; the user can also edit the SQL first or discard it.

### FR-7 Network simulation (needed for meaningful results on one laptop)
- FR-7.1 Per-source simulated latency (ms per round trip) and bandwidth (MB/s), applied in the connector layer.
- FR-7.2 Can be turned off; real (local) timings are also reported.

## 4. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 Correctness | Optimised and baseline results must match the oracle exactly (multiset equality; floats within 1e-6 relative). Zero tolerance. |
| NFR-2 Performance | SF 0.1 workload: optimised strategy should finish every query in < 10 s on a laptop. Optimiser time < 100 ms for ≤ 8 tables. |
| NFR-3 Memory | Engine respects a configurable memory budget (default 1 GB). |
| NFR-4 Observability | Every operator reports rows in/out, time, peak memory. |
| NFR-5 Extensibility | Adding a new source type = implementing one connector interface; no changes to the optimiser. |
| NFR-6 Reproducibility | One command sets up data; one command runs the full benchmark; seeds fixed. |
| NFR-7 Testability | Unit tests for every algorithm; property-based tests comparing strategies; ≥ 80% line coverage on the core engine. |
| NFR-8 Usability | UI usable without reading docs; every error shown in plain words. |
| NFR-9 Security | Read-only DB users for sources; secrets never logged or sent to the UI; SQL to sources built from the plan, not string-pasted from user input. |

## 5. Explicit non-goals

- Not a production database; no durability or concurrency control of our own.
- No cross-source transactions or writes.
- No query result caching in v1 (research extension).
- No authentication in the UI (single-user, local tool).

## 6. Glossary

| Term | Meaning |
|---|---|
| Source | One external system: a PostgreSQL database, a MongoDB database, or a CSV folder |
| Global table | A table name users write in SQL, mapped to one source table/collection/file |
| Fragment / subquery | The part of a plan sent to one source in its native language (SQL or a Mongo pipeline or a CSV scan) |
| Pushdown | Doing work (filter, projection, join, aggregation) at the source instead of in the engine |
| Cardinality | Estimated number of rows an operator produces |
| NDV | Number of distinct values in a column |
| Selectivity | Fraction of rows that pass a predicate (0–1) |
| Semi-join reduction | Sending join keys from one side to filter the other side before transfer |
