# 05 — Frontend Design

## 1. Goals
- Make the engine's work **visible**: which source holds what, what each source can do, what was pushed down, what crossed the "network", and why this plan was chosen.
- Feel like a polished developer tool (think database IDE), dark-first like the concept sketch, with light mode.
- Every screen useful in a live demo / viva in under a minute.

## 2. Stack

| Concern | Choice |
|---|---|
| Framework | React 19 + TypeScript + Vite |
| Styling / components | Tailwind CSS + shadcn/ui (Radix primitives) |
| SQL editor | Monaco editor (syntax highlighting, autocomplete from the catalogue, error markers) |
| Graphs (plans, schema, query graph) | React Flow (+ dagre for auto-layout) |
| Charts | Recharts (or ECharts if we need heavier charts) |
| Tables | TanStack Table + virtualised rows |
| Server state | TanStack Query; WebSocket for live query progress |
| Routing | React Router |

**Visual language:** each source type has a fixed colour used everywhere (PostgreSQL = blue, MongoDB = green, CSV = amber, Engine = violet). A table chip, a plan node, a Gantt bar or a chart series is always coloured by where the work happened.

## 3. Pages

### 3.1 Overview (home)
- Live version of the concept diagram: source cards (type icon, name, health dot, latency, #tables, total rows) → Engine → "Unified results".
- Recent queries with strategy and time; quick actions: *Add source*, *Load demo data (TPC-H SF 0.01)*, *Open workspace*.

### 3.2 Sources
- Card grid of registered sources with health, last analysed time, enable/disable.
- **Add-source wizard:** choose type → connection details (or pick CSV folder) → *Test connection* → discover tables → select tables and set global names → *Analyze*.
- **Source detail** — "what this database offers":
  - **Capabilities matrix** (projection, filter types, joins, aggregation, sort/limit, semi-join) with ✅/⚠️/❌ and a short explanation of each.
  - Tables/collections with row counts and sizes, indexes.
  - Network simulator settings for this source (latency, bandwidth) + measured real latency.
  - Native info: server version, database name, Mongo sampling details.

### 3.3 Catalogue explorer
- Left: tree Source → Table → Columns, with search.
- Table detail tabs:
  - **Columns:** global name, native path (e.g. `address.city`), type, nullable, presence % (Mongo).
  - **Statistics:** row count, NDV, null %, min/max, histogram chart per column; "stats age" + *Re-analyze*.
  - **Preview:** first 50 rows fetched from the source.
  - **Mapping:** rename columns, change type cast, hide columns; validation before saving.
- **Global schema graph:** all global tables as nodes coloured by source, edges for declared/inferred join keys — shows cross-source relationships at a glance. Click a table to open it; click an edge to start a query joining them.

### 3.4 Query workspace (main screen)
- Monaco editor; `⌘/Ctrl + Enter` runs, `⌘/Ctrl + E` explains; autocomplete of global tables/columns showing their source colour; errors underlined at the reported position.
- Toolbar: strategy (Baseline 1 / Baseline 2 / Optimised), toggles (Bloom/semi-join, parallel workers 1–8), network profile, *Run*, *Explain*, *Explain Analyze*, *Compare all*, *Save*.
- Result tabs:
  1. **Results** — virtualised grid, row count, export CSV/JSON, correctness badge (if oracle enabled).
  2. **Plan** — plan tree (React Flow). Each node shows operator, est vs actual rows (bar + q-error colour), time. Fragment nodes show source colour and expand to the **native query** sent (SQL or Mongo pipeline, syntax-highlighted).
  3. **Fragments** — table: source, native query, rows, bytes, real time, simulated network time.
  4. **Timeline** — Gantt chart of fragments per worker, plus engine operators.
  5. **Optimiser** — query graph view; algorithm used (DP/greedy), time, plans considered; **DP table explorer**: list subsets → best sub-plan and cost, step-through mode for teaching; "show greedy plan" overlay for comparison.
  6. **Metrics** — time split (parse/optimise/fetch/execute), peak memory, totals.

### 3.5 Compare view
- Runs the same query under all strategies side by side: rows/bytes transferred, time, memory, intermediate sizes as bar charts; plans next to each other with differing parts highlighted; correctness check across all three.
- This is the single best demo screen for the viva.

### 3.6 Benchmark lab
- Configure: queries (workload set), strategies, scale factors, network profiles, repetitions.
- Live progress; results table; the charts from [04-evaluation-plan.md §7](04-evaluation-plan.md); export CSV/PNG for the report.
- Lists any correctness failures prominently.

### 3.7 History & saved queries
- Searchable log: SQL, strategy, status, duration, rows; open any past query's plan and metrics; re-run.
- Saved queries with tags (includes the TPC-H workload).

### 3.8 Settings
- Network profiles, memory budget, DP→greedy threshold, batch size, default strategy, oracle on/off, theme.

## 4. Must-have features beyond the brief (recommended)
1. **EXPLAIN / EXPLAIN ANALYZE** with estimated vs actual rows — proves the optimiser and cost model work.
2. **Compare view** — one click shows the three strategies' difference.
3. **Network simulator** — without it, everything is on localhost and transfer costs are invisible.
4. **Correctness oracle badge** — shows results match DuckDB.
5. **Capabilities matrix per source** — directly answers "what each database offers".
6. **Demo data loader** — one button to register the Ironleaf demo sources (PostgreSQL, MongoDB, CSV, XML).
7. **Query history with full plans** — doubles as the "query execution logs" ADBMS requirement.
8. **DP table explorer** — makes the ADSA algorithm visible and explainable.

## 5. Out of scope for the UI
Login/users, multi-tenant, editing source data, mobile layout (desktop-first; responsive down to laptop widths only).
