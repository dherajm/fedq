# 07 — Decisions & Open Questions

## Decisions (proposed — confirm or change)

### D1. Backend in Python (FastAPI)
- **Why:** fastest to build; mature drivers (psycopg 3, pymongo); sqlglot for parsing; DuckDB for data generation and the oracle; easy charting for the report.
- **Cost:** slower local processing than Java/C++/Rust.
- **Mitigation:** batch-at-a-time execution; all strategies share the same executor, so comparisons between strategies stay fair. State it in threats to validity.
- **Rejected:** Java (more boilerplate, slower iteration), Rust/C++ (too slow to build solo alongside a full UI).

### D2. Use sqlglot only for parsing; write everything after the AST ourselves
- **Why:** parsing SQL is not the academic contribution; binding, decomposition, pushdown, cost model, join ordering and execution are — and those are all our own code.
- **Rejected:** hand-written parser (a lot of work for little academic value); Apache Calcite / Trino / DuckDB as the engine (they would do the optimisation for us — defeats the purpose).
- sqlglot's own optimiser and transpiler are **not** used.

### D3. Mediator/wrapper architecture with a capability model
- Connectors declare what they can push down; the optimiser asks, so new source types need no optimiser change.

### D4. SQLite for the catalogue; DuckDB only for data generation and the oracle
- DuckDB is never in the query path, so it cannot "help" the results.

### D5. Batch iterator execution, in-memory with a memory budget
- Spill-to-disk (Grace hash join) is an extension, not core.

### D6. Simulated network
- Everything runs on one laptop, so transfer costs would otherwise be near zero. Per-source latency/bandwidth simulation in the connector layer makes the effect of pushdown measurable; real timings are reported too.

### D7. Threads for parallel fragment fetch
- Database drivers release the GIL during I/O, so threads give real parallelism for fetching. CPU-heavy engine operators stay single-threaded in v1.

### D8. Readable TPC-H-derived data, split over four sources
- PG = regions/countries/customers/suppliers, Mongo = orders/order_items, CSV = products, XML = product_suppliers.
- TPC-H's filler text ("Customer#000000042") was replaced with a coherent business (Ironleaf Hardware) so demos and
  English questions make sense; keys, join graph and numeric/date distributions stay TPC-H's (bench/dataset.py).
- Single-source queries (Q1, Q6, Q12) are kept deliberately, to test full pushdown.

### D9. MongoDB orders and lineitems as separate collections in v1
- Embedded documents (`orders.lineitems[]`) are more realistic but need `$unwind` mapping; kept as an extension.

### D10. Exact semi-join pushed to databases; Bloom filter only for file sources
- Neither PostgreSQL nor MongoDB can test a client-supplied Bloom filter natively, so they receive exact key lists (`= ANY`, `$in`, up to 50,000 keys). File connectors read next to the data and accept a Bloom filter (p = 1 %) for large key sets. Documented as a limitation (see 03-algorithms §A7).
- Semi-joins are chosen by estimated net saving, including the cost of waiting for the producer; at most one per fragment, no cycles.

### D16. Calibrated cost model, with pooled PostgreSQL connections
- The first benchmark showed the optimiser choosing a semi-join that made Q12 slower. Causes found: fetch costs ignored per-fragment overhead and full scans, the fetch-size estimate wrongly included predicates FedQ applies after fetching, and every PostgreSQL fragment opened a new connection (3–9 ms, more than the query).
- Fixes: richer fragment cost (overhead, scan, row, value terms per source kind) fitted by `bench/calibrate.py`; index-aware scan estimate; fetched-rows estimate before engine-side filters; semi-join gain measured on the fetch critical path with a safety margin; a small connection pool in the PostgreSQL connector (read-only fragment queries only).

### D17. Datasets side by side, one active in the catalogue
- Each scale factor / skew is loaded into its own databases, folders and oracle (`fedq/datasets.py`); switching re-points the four demo sources and re-runs ANALYZE instead of reloading (seconds vs minutes). Only one is active because the tables share names and unqualified queries must stay unambiguous. Tests pin `sf0.01`.
- ANALYZE samples tables above 100k rows (reservoir sampling, Duj1 NDV estimator) so that SF 1 statistics fit in memory.

### D11. Local services via Homebrew, not Docker
- Docker is not installed on this Mac; PostgreSQL 18 already is. A `docker-compose.yml` can be added later for reproducibility on other machines.

### D12. Solo project, no fixed schedule
- Work proceeds milestone by milestone in dependency order; no time estimates. Each release must be complete and working before the next begins.

### D13. Name: "FedQ" (placeholder — rename freely)

### D14. XML as a fourth source type
- A folder of `.xml` files, one table per file, one row per child of the root; attributes and (nested) child elements
  become columns. Streamed with `iterparse` and parsed through `defusedxml` (no entity expansion, no DTDs).
- Shares the read-filter-project code with CSV (`connectors/filebased.py`); capability level "connector".

### D15. English questions → SQL with a small local model, approved by the user
- Runs through Ollama on this machine; no paid or remote API. The model only proposes SQL; FedQ's binder checks it
  (one automatic repair round on error) and the user approves before anything runs.
- The prompt is built from the live catalogue: tables, columns, types, people-written column descriptions, the value
  lists ANALYZE collects (MCVs), date ranges, join keys inferred from column names, and value linking (words in the
  question that are stored values, e.g. "Bengaluru" → customers.city).
- Model chosen by `bench/nl_eval.py` (25 questions, execution accuracy vs the DuckDB oracle, latency).

## Open questions for you

| # | Question | Why it matters | My default if you don't decide |
|---|---|---|---|
| Q1 | Is Python acceptable to your evaluators, or do they expect Java/C++ for ADSA? | Changes the whole stack | Python |
| Q2 | Should core data structures be our own (hash table, heap) rather than Python built-ins? | Some ADSA graders want to see them implemented | Own heap and Bloom filter (used in the engine); own open-addressing hash table implemented and benchmarked against `dict`, but the engine uses `dict` for speed |
| Q3 | Is using a library (sqlglot) for SQL parsing acceptable? | Evaluators may want a hand-written parser | Use sqlglot |
| Q4 | Does your college require specific documents (SRS in IEEE format, UML diagrams, project report template)? | We can produce them from these docs | Markdown docs as here |
| Q5 | Which R3 extensions interest you most? | Decide once R2 is done | DP explorer + join-algorithm comparison (+ Bloom, already planned) |
| Q6 | Install Docker for a one-command setup, or stay with Homebrew? | Reproducibility on examiners' machines | Homebrew now, compose file later |
| Q7 | Should the UI support writing SQL only, or also a visual query builder? | A builder is extra work | SQL only |
