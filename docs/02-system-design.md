# 02 — System Design

## 1. Architecture overview

```mermaid
flowchart TB
    subgraph UI["Web UI (React + TypeScript)"]
        SRC[Sources & Catalogue Explorer]
        WS[Query Workspace + EXPLAIN]
        BL[Benchmark Lab]
        HI[History & Logs]
    end

    UI -- REST + WebSocket --> API

    subgraph ENGINE["FedQ Engine (Python, FastAPI)"]
        API[API layer]
        CAT[(Metadata Catalogue<br/>SQLite)]
        P[Parser & Binder<br/>sqlglot AST → bound logical plan]
        D[Decomposer<br/>+ pushdown rules]
        O[Optimiser<br/>cardinality + cost model<br/>DP / greedy join order]
        S[Scheduler<br/>priority queue, worker pool]
        X[Executor<br/>hash join, hash aggregate, sort, limit]
        M[Metrics & Query Log]
        API --> P --> D --> O --> S --> X --> API
        P -. schema .-> CAT
        O -. stats .-> CAT
        X --> M
    end

    subgraph CONN["Connector layer (+ network simulator)"]
        PGC[PostgreSQL connector<br/>SQL generator]
        MGC[MongoDB connector<br/>aggregation pipeline generator]
        CSC[CSV connector<br/>streaming scan + filter]
    end

    S --> PGC & MGC & CSC
    PGC --> PG[(PostgreSQL)]
    MGC --> MG[(MongoDB)]
    CSC --> FS[(CSV files)]

    ORA[(Oracle: DuckDB with all data)] -. correctness check .- BL
```

**Style:** a *mediator / wrapper* architecture, the classic federated design. The engine (mediator) owns the global schema and plans queries; each connector (wrapper) translates plan fragments into one source's native language and returns rows in a common format.

## 2. Components

### 2.1 Connector layer (wrappers)

One interface, three implementations. The optimiser never knows source details: it only asks connectors what they can do and how much it will cost.

```python
class Connector(Protocol):
    kind: str                                   # "postgres" | "mongodb" | "csv" | "xml"
    def test_connection(self) -> Health: ...
    def discover(self) -> list[TableSchema]: ...           # tables + columns + types
    def collect_stats(self, table, columns) -> TableStats: ...
    def capabilities(self) -> Capabilities: ...
    def translate(self, fragment: Fragment) -> NativeQuery: ...   # shown in EXPLAIN
    def execute(self, q: NativeQuery, batch_size: int) -> Iterator[Batch]: ...
    def cost_params(self) -> SourceCostParams: ...          # latency, bandwidth, per-row cost
```

**Capabilities** (what can be pushed down):

| Capability | PostgreSQL | MongoDB | CSV / XML |
|---|---|---|---|
| Projection | ✅ `SELECT cols` | ✅ `$project` | ⚠️ in connector (reads whole row, ships only needed cols) |
| Filter: comparisons, AND/OR/NOT, IN, BETWEEN, IS NULL | ✅ | ✅ `$match` | ⚠️ in connector |
| Filter: LIKE | ✅ | ✅ `$regex` (prefix/contains) | ⚠️ in connector |
| Join between two tables in the same source | ✅ | ❌ (`$lookup` exists but slow; not used in v1) | ❌ |
| Aggregation (GROUP BY + aggregates) | ✅ | ✅ `$group` | ❌ |
| ORDER BY / LIMIT | ✅ | ✅ `$sort` / `$limit` | ❌ |
| Semi-join key list (`IN (...)`) | ✅ `= ANY($1)` | ✅ `$in` | ⚠️ in connector |
| Index awareness | ✅ reads `pg_indexes` | ✅ reads `listIndexes` | optional: build hash index at registration |

"⚠️ in connector" means the CSV connector does the work while reading the file, so the **engine** receives fewer rows/columns. We count CSV "transfer" as the bytes leaving the connector, and record file bytes read separately so this is reported honestly.

**Generated native queries are built from the plan tree, never by pasting user text.** PostgreSQL literals go through psycopg parameter binding; Mongo filters are built as Python dicts.

**MongoDB specifics**
- Schema inference: sample N documents (default 1000, `$sample`), record per field path: types seen, presence ratio. Nested objects flattened to dotted paths (`address.city` → global column `address_city`). Arrays are left as JSON in v1 (stretch: `$unwind` mapping).
- Type mapping: `ObjectId → text`, `Date → timestamp`, `Decimal128 → numeric`, `int/long → int`, `double → float`, missing field → `NULL`.
- Aggregation pushdown only when every group-by column and aggregate maps cleanly to `$group`.

**CSV specifics**
- A CSV source = a folder; each file = one table. Type inference on a sample with manual override.
- Streaming reader (`csv` module) in batches; filters and projections applied while reading.
- Stats computed at `ANALYZE` time by a full scan.

**XML specifics**
- An XML source = a folder; each `.xml` file = one table; each child of the root element = one row.
- Columns: attributes (`@id` → `id`) and child elements, nested elements flattened (`terms/currency` → `terms_currency`).
- Streaming parse (`iterparse`, rows freed as they are consumed) through `defusedxml`, which rejects DTDs and entity
  expansion. Shares filter/projection code with CSV (`connectors/filebased.py`).

### 2.2 Network simulator
Wraps every connector's `execute`. For each batch it measures serialised size (bytes), then sleeps `latency` once per round trip (first batch) and `bytes / bandwidth` per batch. Settings per source, e.g. Postgres 5 ms / 100 MB/s, Mongo 20 ms / 50 MB/s, CSV 50 ms / 20 MB/s ("remote file share"). This makes the cost of moving data visible on one laptop, and is the main knob for the experiments. Real and simulated times are both logged.

### 2.3 Metadata catalogue
Stored in a local **SQLite** file (`fedq_catalog.db`), separate from the user's data.

```
source(id, name, kind, config_json, secret_ref, enabled, created_at)
source_cost(source_id, latency_ms, bandwidth_mbps, per_row_us)
global_table(id, name UNIQUE, source_id, native_name, row_count, avg_row_bytes, analyzed_at)
global_column(id, table_id, name, native_path, type, nullable, ordinal)
column_stats(column_id, ndv, null_frac, min_val, max_val, histogram_json, analyzed_at)
index_info(table_id, columns_json, unique)
foreign_key_hint(from_table, from_cols, to_table, to_cols)     -- declared or inferred, used in UI + estimates
saved_query(id, name, sql, tags)
query_log(id, sql, strategy, status, error, plan_json, metrics_json, started_at, duration_ms)
benchmark_run(id, config_json, started_at) / benchmark_result(run_id, query, strategy, sf, rep, metrics_json, correct)
```

### 2.4 Parser & binder
- **Parsing:** `sqlglot` turns SQL text into an AST (decision rationale in [07-decisions.md](07-decisions.md)). Everything after the AST is our own code.
- **Binding:** resolve every table to a global table and every column to `(table_alias, column)`; expand `*`; check types; reject unsupported features with a clear message.
- **Normalisation:** split WHERE into conjuncts (CNF on AND); classify each conjunct:
  - *local predicate*: refers to one table → candidate for pushdown;
  - *join predicate*: `a.x = b.y` across two tables → edge in the query graph;
  - *complex predicate*: refers to ≥ 2 tables but not an equi-join → evaluated after the join that brings those tables together.
- Output: a **query graph** (nodes = table references with their local predicates and needed columns; edges = equi-join predicates) plus the "top" part (group by, aggregates, having, order, limit, final projection).

### 2.5 Logical plan & decomposition
Logical operators: `Scan`, `Filter`, `Project`, `Join`, `Aggregate`, `Sort`, `Limit`, `Distinct`.

Decomposition rules (applied by strategy):

| Rule | baseline_full | baseline_pushdown | optimized |
|---|---|---|---|
| Push local filters to source | ❌ | ✅ | ✅ |
| Push projections (only needed columns) | ❌ | ✅ | ✅ |
| Merge same-source joins into one fragment | ❌ | ❌ | ✅ (when cost says so) |
| Push aggregation to source (single-source query, or pre-aggregation before join when safe) | ❌ | ❌ | ✅ |
| Cost-based join order | ❌ (order as written) | ❌ (order as written) | ✅ DP ≤ 10 tables, greedy above |
| Semi-join / Bloom reduction | ❌ | ❌ | toggle |
| Parallel fragment fetch | toggle | toggle | ✅ |

**Same-source join merging:** if `customer` and `nation` both live in Postgres and are joined, the optimiser may send one SQL join to Postgres instead of two scans. The DP treats such a merged fragment as a candidate with its own cost, so merging only happens when cheaper (it usually is, since fewer rows cross the network).

**Aggregation pushdown safety:** a query touching a single source can push the whole `GROUP BY`. Across sources, pre-aggregation below a join (eager aggregation) is only valid in specific cases (group-by columns include the join key, and aggregates are decomposable: SUM/COUNT/MIN/MAX, AVG as SUM+COUNT). v1 implements the single-source case; eager aggregation is a research extension.

### 2.6 Optimiser
1. **Cardinality estimation** (from catalogue stats)
   - `col = const`: `1/NDV` (or histogram bucket if available)
   - range: histogram fraction, fallback `(hi − lo)/(max − min)`
   - `IN (k values)`: `k/NDV`; `LIKE 'abc%'`: 0.1 default; `IS NULL`: `null_frac`
   - AND: product (independence assumption); OR: `s1 + s2 − s1·s2`
   - equi-join `R ⋈ S on R.a = S.b`: `|R|·|S| / max(NDV(a), NDV(b))`
   - group by: `min(Π NDV(groupcols), input rows)`
2. **Cost model** (units = estimated milliseconds)

   ```
   cost(fragment at source s, kind k) = overhead_k + latency_s + rows·width / bandwidth_s
                                       + scanned·scan_k + rows·row_k + rows·columns·value_k
   cost(hash join)            = c_build·|build| + c_probe·|probe| + c_out·|out|
   cost(aggregate)            = c_agg·|input| + c_group·|groups|
   cost(filter)               = c_filter·|input|
   ```
   - `rows` is what the source returns, i.e. the estimate *before* predicates FedQ must evaluate itself (column-to-column comparisons in MongoDB, for example).
   - `scanned` is the table size when the source must read every row: always for CSV/XML, and for PostgreSQL/MongoDB unless a pushed predicate (or a semi-join key list) is on the leading column of an index from the catalogue; otherwise 0.
   - All constants are fitted on the target machine by `bench/calibrate.py` (see §2.6.1) and loaded from `data/calibration.json`; built-in defaults are used until then.
   - Join ordering adds fragment and operator costs. Semi-join choice instead compares the **critical path** of the fetch DAG (fragments run in parallel; a reduced fragment starts when its producer ends).

### 2.6.1 Calibration (`fedq/calibrate.py`)
- **Engine operators:** hash join (18 build/probe/match combinations), hash aggregate and filter (9 sizes each) on synthetic rows; fitted R² ≥ 0.995.
- **Sources:** for every catalogue table, fetches filtered on an indexed column (reads ≈ returns), on a non-indexed column (reads all, returns little) and unfiltered, each with 1, half and all columns; network simulation off.
- **Fit:** own non-negative least squares (normal equations, Gaussian elimination, active set), weighted by 1/time so that small and large fetches count equally (relative error).
- **Identifiability rules, recorded in the file:** when a kind has a single table size (one CSV, one XML file), the fixed overhead cannot be separated from the scan cost and is folded into it; when a fit explains too little (R² < 0.5, e.g. PostgreSQL tables of ≤ 1,500 rows at SF 0.01), the default per-row costs are kept and only the overhead is fitted. Re-run calibration after loading a larger scale factor.
3. **Join enumeration**: DP over connected subsets of the query graph (≤ 10 tables) or greedy (larger); see [03-algorithms.md](03-algorithms.md).
4. **Physical choices**: build side of each hash join = smaller estimated input; whether to apply semi-join reduction; where to place complex predicates.
5. Output: a **physical plan DAG** with estimates on every node, serialised to JSON for EXPLAIN and the UI.

### 2.7 Scheduler
- Leaf fragments that don't depend on each other are put into a **priority queue** keyed by estimated cost and run on a pool of `k` workers (threads; drivers release the GIL during I/O).
- Policy options (compared in experiments): FIFO, shortest-job-first, longest-job-first (LPT, best for makespan).
- With semi-join reduction, a fragment can depend on another fragment's keys: the scheduler handles this as a DAG (a fragment becomes ready when its dependencies finish).
- Produces a timeline (start/end per fragment per worker) for the Gantt chart in the UI.

### 2.8 Executor
- **Batch-at-a-time iterator model** (Volcano style, but each `next()` returns a batch of ~1,024 rows) to keep Python overhead down.
- Row format: tuples + a schema object (column names, types); batches are lists of tuples.
- Operators: `SourceScan` (pulls batches from a connector), `Filter`, `Project`, `HashJoin`, `HashAggregate`, `Sort` (in-memory; external merge sort as an extension), `Limit`, `Distinct`.
- Every operator records rows in/out, wall time, and memory (estimated via `tracemalloc` snapshots and row-size accounting).
- Memory budget: hash-join build sides and aggregation tables check the budget; on overflow v1 fails with a clear error, extension = Grace hash join with spill to disk.

### 2.9 Metrics & logging
Per query: parse/bind time, optimisation time, per-fragment (native query text, rows, bytes, real + simulated time), per-operator stats, peak memory, total time, result row count, result checksum. Stored in `query_log` and streamed to the UI.

## 3. Query lifecycle (worked example)

```sql
SELECT c.name, SUM(o.amount) AS total_purchase
FROM customers c JOIN orders o ON c.customer_id = o.customer_id
WHERE c.city = 'Bengaluru'
GROUP BY c.name;
```

1. **Parse/bind:** `customers` → Postgres `public.customers`; `orders` → Mongo `shop.orders`.
2. **Classify:** `c.city = 'Bengaluru'` local to `c`; `c.customer_id = o.customer_id` join edge.
3. **Needed columns:** `c: customer_id, name, city` (city only for filtering), `o: customer_id, amount`.
4. **Fragments (optimized):**
   - Postgres: `SELECT customer_id, name FROM public.customers WHERE city = $1` (params: `['Bengaluru']`)
   - Mongo: `[{ $project: { _id: 0, customer_id: 1, amount: 1 } }]`
   - With semi-join enabled and few customers: run Postgres first, then Mongo with `{ $match: { customer_id: { $in: [101] } } }`
5. **Engine:** hash join (build on customers, the smaller side), hash aggregate by `name`, return `Ravi | 7000`.
6. **Baseline_full** would fetch *all* customers and *all* orders with all columns; EXPLAIN ANALYZE shows the difference in rows and bytes.

## 4. API (REST + WebSocket)

| Method & path | Purpose |
|---|---|
| `GET /api/sources` · `POST /api/sources` · `PATCH/DELETE /api/sources/{id}` | Manage sources |
| `POST /api/sources/test` | Test a connection without saving |
| `POST /api/sources/{id}/discover` | Refresh schema from source |
| `POST /api/sources/{id}/analyze` | Collect statistics |
| `GET /api/catalog` | Global schema: tables, columns, types, source, stats |
| `GET /api/catalog/tables/{name}` · `GET .../preview?limit=50` | Table detail and sample rows |
| `PUT /api/catalog/tables/{name}/mapping` | Edit schema mapping (rename, cast, hide column) |
| `POST /api/query` `{sql, strategy, options}` | Run; returns `query_id`, first page, metrics |
| `POST /api/explain` `{sql, strategy, analyze}` | Plan JSON (+ actuals if analyze) |
| `GET /api/query/{id}/rows?page=` · `GET .../export?format=csv` | Pagination and export |
| `POST /api/query/{id}/cancel` | Cancel |
| `WS /ws/query/{id}` | Live progress: fragment started/finished, rows so far |
| `GET /api/history` · `GET/POST /api/saved-queries` | History, saved queries |
| `GET /api/bench/options` · `POST /api/bench/run` · `GET /api/bench/jobs/{id}` · `POST /api/bench/jobs/{id}/cancel` · `GET /api/bench/results[/{id}]` | Benchmark Lab: options, start a run (background thread), progress and partial results, stop, saved runs |
| `GET /api/settings/network` · `PUT ...` | Network simulator settings |

Plan JSON shape (used by EXPLAIN view):

```json
{
  "strategy": "optimized",
  "optimizer": {"algorithm": "dp", "time_ms": 3.1, "plans_considered": 84},
  "root": {
    "id": "n1", "op": "HashAggregate", "keys": ["c.name"], "est_rows": 12, "act_rows": 1,
    "children": [{
      "id": "n2", "op": "HashJoin", "build": "left", "on": [["c.customer_id","o.customer_id"]],
      "est_rows": 30, "act_rows": 2,
      "children": [
        {"id": "f1", "op": "Fragment", "source": "pg_main", "native": "SELECT ...", "est_rows": 10, "act_rows": 1, "bytes": 48},
        {"id": "f2", "op": "Fragment", "source": "mongo_shop", "native": "[{...}]", "est_rows": 3, "act_rows": 3, "bytes": 96}
      ]
    }]
  },
  "timeline": [{"fragment": "f1", "worker": 0, "start_ms": 0, "end_ms": 7}]
}
```

## 5. Code layout

```
fedq/
├── backend/
│   ├── fedq/
│   │   ├── api/            # FastAPI routers, websocket, pydantic models
│   │   ├── catalog/        # SQLite store, schema inference, stats (ANALYZE), mapping
│   │   ├── connectors/     # base.py, postgres.py, mongodb.py, filebased.py, csvfile.py, xmlfile.py
│   │   ├── nl/             # assistant.py: English -> SQL via a local model (Ollama)
│   │   ├── sql/            # parse.py (sqlglot wrapper), binder.py, expressions.py
│   │   ├── planner/        # logical.py, query_graph.py, decompose.py, pushdown.py
│   │   ├── optimizer/      # cardinality.py, cost.py, joinorder.py (DP + greedy)
│   │   ├── executor/       # operators/*.py, scheduler.py, memory.py
│   │   ├── algorithms/     # bloom.py, heap.py (own PQ), hashing utils — standalone + tested
│   │   └── metrics/        # timers, query log
│   └── tests/              # unit, integration (real DBs), property-based (hypothesis)
├── frontend/               # React + Vite + TS
├── bench/                  # dataset.py, load_data.py, workload/*.sql, check.py, run.py, calibrate.py, nl_eval.py
├── data/                   # generated CSVs (gitignored)
└── docs/
```

## 6. Error handling

| Situation | Behaviour |
|---|---|
| Syntax error | 400 with message + line/column; UI underlines in editor |
| Unknown table/column, ambiguity | 400 with suggestion ("did you mean `customers.name`?") |
| Unsupported SQL feature | 400 naming the feature and that it's on the roadmap |
| Source unreachable | Query fails with the source name; health turns red |
| Source query error | Fails with source name + native query + source's message |
| Timeout / cancel | All running fragments cancelled (Postgres `cancel()`, Mongo `killCursors`, CSV stop) |
| Memory budget exceeded | Fails naming the operator and estimate vs budget |
| Stale stats | Planning still works; UI shows "stats are N days old / missing — run ANALYZE" |
