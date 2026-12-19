# 08 — Development Environment Setup (macOS)

## What is installed on this Mac (updated 2026-12-15)

| Tool | Status |
|---|---|
| PostgreSQL 18 (Homebrew `postgresql@18`) | ✅ running as a brew service |
| MongoDB 9.0 (Homebrew `mongodb/brew/mongodb-community`, tap trusted) + mongosh | ✅ running as a brew service |
| uv | ✅ — backend env uses **Python 3.14** (all dependencies have wheels) |
| Node.js 26 | ✅ |
| Docker | not installed (not needed) |
| Ollama | ✅ — local models for English → SQL (`ollama serve`; see README) |

## Databases created by `bench/load_data.py`

| Database | Contents |
|---|---|
| PostgreSQL `fedq_crm_<dataset>` (e.g. `fedq_crm_sf0_1`) | regions, countries, customers, suppliers |
| PostgreSQL `fedq_shop` | brief example: customers |
| MongoDB `fedq_orders_<dataset>` | orders, order_items (dates as BSON Date, decimals as double) |
| MongoDB `fedq_shop` | brief example: orders |
| `data/datasets/<dataset>/csv_catalog/` | products.csv |
| `data/datasets/<dataset>/xml_supply/` | product_suppliers.xml |
| `data/csv_shop/` | brief example: products.csv |
| `data/datasets/<dataset>/oracle.duckdb` | all eight tables — correctness oracle only (+ `manifest.json` with row counts) |
| `data/active_dataset.txt` | which dataset the catalogue currently points at |
| `data/fedq_catalog.db` | FedQ's own metadata catalogue (SQLite) |

FedQ connects to PostgreSQL as the read-only role `fedq_reader` (SELECT only).

## Known quirks
- The editable install of the backend package does not create its `.pth` path file, so `pytest` uses
  `pythonpath = ["."]` and the `bench/` scripts add `backend/` to `sys.path` themselves. Always run them from `backend/`.

See the root [README](../README.md) for the run commands.
