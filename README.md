# FedQ: Federated Database Query Engine

One SQL query (or a plain-English question) over **PostgreSQL**, **MongoDB**, **CSV files** and **XML files**, answered
in place without copying the data into a central store.

FedQ follows the mediator-wrapper architecture. Each source declares what it can evaluate, and a cost-based optimiser
decides what to push down, in which order to join, and which semi-joins to apply:

- statistics from reservoir sampling, the Duj1 distinct-value estimator and equi-depth histograms;
- a cost model in milliseconds, calibrated on the machine with non-negative least squares;
- bushy join ordering by dynamic programming over connected subsets (greedy above 10 tables), where pushing a
  same-source join into its source is just another candidate plan;
- filter, projection and GROUP BY pushdown;
- semi-join reduction with exact key lists for databases and Bloom filters for files, chosen greedily with one step of
  lookahead on the critical path;
- parallel fetches scheduled with Kahn's algorithm and a binary heap, combined with hash joins and hash aggregation.

Every result can be checked against a DuckDB reference copy of the data. English questions are turned into SQL by a
small model running locally through Ollama; the SQL is validated and you approve it before it runs.

Developed for the courses Advanced Data Structures and Algorithms (ADSA) and Advanced Database Management Systems
(ADBMS), M.Tech CSE, RV University, Bengaluru. Design documents are in [docs/](docs/README.md).

## Results at a glance

TPC-H-derived workload of 11 queries, simulated LAN (1 ms, 1 GB/s), results in [bench/results](bench/results):

| Data set | Fetch everything | FedQ optimised | Speed-up (geo. mean) | Less data moved (geo. mean) |
|---|---|---|---|---|
| SF 0.01 | 7.15 s | 0.49 s | 16.0x | 428x |
| SF 0.1 | 73.3 s | 4.27 s | 22.7x | 635x |
| SF 0.1, skewed | 75.5 s | 4.56 s | 21.2x | 554x |
| SF 1 | 767 s | 70.7 s | 15.9x | 627x |

All 242 measured results matched the DuckDB reference.

## Requirements

- macOS with Homebrew (other platforms work with the equivalent packages)
- PostgreSQL 18 and MongoDB (Community)
- Python 3.12 or later, with [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Node.js 20 or later
- Optional: [Ollama](https://ollama.com) for English questions

Python dependencies are declared in `backend/pyproject.toml` (locked in `backend/uv.lock`). For pip users the same
pinned versions are exported to `requirements.txt` (runtime) and `requirements-dev.txt` (adds the test tools):

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
```

With pip, run the commands below from `backend/` with `python` instead of `uv run python`.

## Run it

Prerequisites (macOS, Homebrew): `postgresql@18`, `mongodb-community`, `uv`, Node.js, and optionally Ollama for
English questions.

```bash
brew services start postgresql@18
```
```bash
brew services start mongodb-community
```

Install and load the demo data (Ironleaf Hardware, TPC-H-derived, SF 0.01, split across the four sources, plus the
brief's small shop example):

```bash
cd backend && uv sync && uv run python ../bench/load_data.py --sf 0.01 --shop && uv run python -m fedq.demo
```

Start the API (port 8000) and the UI (port 5173), each in its own terminal:

```bash
cd backend && uv run uvicorn fedq.api.app:app --port 8000
```
```bash
cd frontend && npm install && npm run dev
```

Open http://localhost:5173. On the Sources page, click **Analyze** on each source once (the optimiser and the
English-to-SQL assistant both use the statistics).

For English questions, run the local model server and pull the model (about 2 GB, once):

```bash
ollama serve
```
```bash
ollama pull qwen2.5-coder:3b
```

Choose another model with `FEDQ_NL_MODEL=<name>`; `bench/nl_eval.py` compares models on 25 questions.

## Check correctness

```bash
cd backend && uv run pytest -q
```
```bash
cd backend && uv run python ../bench/check.py
```

`check.py` runs every workload query (`bench/workload/*.sql`) under all three strategies and compares each result with
DuckDB.

## Benchmark

```bash
cd backend && uv run python ../bench/run.py --profile lan --reps 3
```

Before benchmarking on a new machine (or after loading a larger scale factor), calibrate the cost model:

```bash
cd backend && uv run python ../bench/calibrate.py
```

It times engine operators and source fetches, fits the cost constants and writes `data/calibration.json`
(restart the API to pick it up). `bench/run.py` then runs the workload under each strategy (add ablations with `--variants optimized opt_no_semijoin opt_no_aggregate opt_greedy`),
checks every answer against DuckDB and saves `bench/results/bench_<time>.json`. The **Benchmark Lab** page runs the same
thing from the browser, shows progress, and charts saved runs.

### Larger and skewed data

Each scale factor (and skewed variant) is its own dataset with its own databases, files and oracle, so several can be
loaded side by side:

```bash
cd backend && uv run python ../bench/load_data.py --sf 0.1 1
```
```bash
cd backend && uv run python ../bench/load_data.py --sf 0.1 --skew 3
```

`--skew 3` draws customers on orders and products on order lines from a power law (the top 1 % of products get
~21 % of lines). The catalogue holds one dataset at a time; switch with the Dataset picker in the Benchmark Lab, or:

```bash
cd backend && uv run python -m fedq.demo sf0.1
```

Switching re-points the four sources, rediscovers them and re-runs ANALYZE (about 9 s at SF 0.1, a minute at SF 1).
`bench/run.py --dataset sf1` switches before benchmarking. Tests always use `sf0.01`.

## Layout

| Path | What |
|---|---|
| `backend/fedq/sql` | Parser wrapper (sqlglot), binder, FedQ's expression IR, evaluator |
| `backend/fedq/connectors` | PostgreSQL, MongoDB, CSV and XML connectors (wrappers) |
| `backend/fedq/nl` | English → SQL assistant (local model via Ollama) |
| `backend/fedq/catalog` | SQLite metadata catalogue, ANALYZE statistics and histograms |
| `backend/fedq/optimizer` | Cardinality estimation, cost model, join ordering (DP, greedy) |
| `backend/fedq/planner` | Strategies, fragments, physical plan |
| `backend/fedq/executor` | Hash join, hash aggregate, sort…; priority-queue scheduler |
| `backend/fedq/algorithms` | Own binary heap and Bloom filter |
| `backend/fedq/benchmark.py` | Benchmark runner (workload × strategies × repetitions, checked against DuckDB) |
| `backend/fedq/api` | FastAPI HTTP API |
| `frontend/` | React UI |
| `bench/` | Dataset generator, data loader, workload, correctness harness, benchmark runner, English-to-SQL evaluation |

## Demo data: Ironleaf Hardware

A fictional wholesaler of door, cabinet and plumbing hardware. Its customers and suppliers are in the CRM
(PostgreSQL), orders come from the web shop (MongoDB), the product catalogue is a CSV export, and suppliers send
price lists as XML. The data is generated from TPC-H (`bench/dataset.py`): same keys, join graph, row counts and
value distributions, with readable names and values and dates in 2020–2026.

## Demo sources

| Source | Type | Tables |
|---|---|---|
| `crm_pg` | PostgreSQL `fedq_crm_<dataset>` | regions, countries, customers, suppliers |
| `orders_mongo` | MongoDB `fedq_orders_<dataset>` | orders, order_items |
| `catalog_csv` | CSV `data/datasets/<dataset>/csv_catalog` | products |
| `supply_xml` | XML `data/datasets/<dataset>/xml_supply` | product_suppliers |
| `shop_pg`, `shop_mongo`, `shop_csv` | the brief's example (disabled by default because it also has an `orders` table) |

To run the brief's example, enable the shop sources on the Sources page and write `shop_mongo.orders`
(or disable `orders_mongo`):

```sql
SELECT c.name, SUM(o.amount) AS total_purchase
FROM customers c JOIN shop_mongo.orders o ON c.customer_id = o.customer_id
WHERE c.city = 'Bengaluru'
GROUP BY c.name;
```

## License

Released under the [MIT License](LICENSE).
