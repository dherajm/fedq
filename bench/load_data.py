"""Load the Ironleaf Hardware dataset (TPC-H-derived, see bench/dataset.py) into the four sources.

Usage (from backend/):  uv run python ../bench/load_data.py --sf 0.01
                        uv run python ../bench/load_data.py --shop   (the tiny example from the brief)

Split (see docs/04-evaluation-plan.md):
  PostgreSQL  fedq_crm           regions, countries, customers, suppliers
  MongoDB     fedq_orders        orders, order_items
  CSV         data/csv_catalog/  products.csv
  XML         data/xml_supply/   product_suppliers.xml
The oracle (data/oracle.duckdb) holds all eight tables for correctness checks.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import decimal
import os
import shutil
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import duckdb
import psycopg
from pymongo import ASCENDING, MongoClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from fedq import datasets  # noqa: E402
from dataset import CSV_TABLES, MONGO_INDEXES, MONGO_TABLES, PG_TABLES, PRIMARY_KEYS, XML_TABLES, build

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PG_ADMIN_DSN = os.environ.get("FEDQ_PG_ADMIN_DSN", "dbname=postgres")
MONGO_URI = os.environ.get("FEDQ_MONGO_URI", "mongodb://localhost:27017")
READER_ROLE = "fedq_reader"


DUCK_TO_PG = {
    "BIGINT": "bigint",
    "INTEGER": "integer",
    "VARCHAR": "text",
    "DATE": "date",
    "DOUBLE": "double precision",
}


def pg_type(duck_type: str) -> str:
    if duck_type.startswith("DECIMAL"):
        return "numeric" + duck_type[len("DECIMAL"):]
    return DUCK_TO_PG[duck_type]


def ensure_pg_database(name: str) -> None:
    with psycopg.connect(PG_ADMIN_DSN, autocommit=True) as con:
        con.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        con.execute(f"CREATE DATABASE {name}")
        exists = con.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [READER_ROLE]).fetchone()
        if not exists:
            con.execute(f"CREATE ROLE {READER_ROLE} LOGIN")


def load_pg(duck: duckdb.DuckDBPyConnection, dbname: str, tables: list[str], pks: dict) -> None:
    ensure_pg_database(dbname)
    with psycopg.connect(f"dbname={dbname}") as con:
        for t in tables:
            cols = duck.execute(f"DESCRIBE {t}").fetchall()
            ddl = ", ".join(f"{c[0]} {pg_type(c[1])}" for c in cols)
            pk = pks.get(t)
            if pk:
                ddl += f", PRIMARY KEY ({', '.join(pk)})"
            con.execute(f"CREATE TABLE {t} ({ddl})")
            names = ", ".join(c[0] for c in cols)
            with con.cursor().copy(f"COPY {t} ({names}) FROM STDIN") as cp:
                for row in duck.execute(f"SELECT * FROM {t}").fetchall():
                    cp.write_row(row)
            con.execute(f"ANALYZE {t}")
        con.execute(f"GRANT CONNECT ON DATABASE {dbname} TO {READER_ROLE}")
        con.execute(f"GRANT USAGE ON SCHEMA public TO {READER_ROLE}")
        con.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {READER_ROLE}")
        con.commit()


def to_mongo_value(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        return dt.datetime(v.year, v.month, v.day)
    return v


def load_mongo(duck: duckdb.DuckDBPyConnection, dbname: str, tables: list[str], indexes: dict) -> None:
    client = MongoClient(MONGO_URI)
    client.drop_database(dbname)
    db = client[dbname]
    for t in tables:
        cur = duck.execute(f"SELECT * FROM {t}")
        names = [d[0] for d in cur.description]
        while True:
            chunk = cur.fetchmany(20_000)
            if not chunk:
                break
            db[t].insert_many([{n: to_mongo_value(v) for n, v in zip(names, row)} for row in chunk], ordered=False)
        for keys in indexes.get(t, []):
            db[t].create_index([(k, ASCENDING) for k in keys])
    client.close()


def write_csv(duck: duckdb.DuckDBPyConnection, folder: Path, tables: list[str]) -> None:
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for t in tables:
        cur = duck.execute(f"SELECT * FROM {t}")
        names = [d[0] for d in cur.description]
        with open(folder / f"{t}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(names)
            while True:
                chunk = cur.fetchmany(50_000)
                if not chunk:
                    break
                w.writerows(chunk)


def write_xml(duck: duckdb.DuckDBPyConnection, folder: Path, tables: list[str],
              row_tag: dict[str, str], attrs: dict[str, list[str]]) -> None:
    """One file per table: <table><row_tag attr="..."><col>value</col>...</row_tag>...</table>.
    Key columns are written as attributes and the rest as child elements, as real feeds mix both."""
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for t in tables:
        cur = duck.execute(f"SELECT * FROM {t}")
        names = [d[0] for d in cur.description]
        tag, attr_cols = row_tag[t], set(attrs.get(t, []))
        with open(folder / f"{t}.xml", "w", encoding="utf-8") as f:
            f.write(f'<?xml version="1.0" encoding="UTF-8"?>\n<{t}>\n')
            while True:
                chunk = cur.fetchmany(50_000)
                if not chunk:
                    break
                for row in chunk:
                    a = "".join(f" {n}={quoteattr(str(v))}" for n, v in zip(names, row)
                                if n in attr_cols and v is not None)
                    body = "".join(f"<{n}>{escape(str(v))}</{n}>" for n, v in zip(names, row)
                                   if n not in attr_cols and v is not None)
                    f.write(f"  <{tag}{a}>{body}</{tag}>\n")
            f.write(f"</{t}>\n")


def load_ironleaf(sf: float, skew: float = 0.0) -> str:
    """Generate one dataset into its own databases and folders (fedq.datasets.locations)."""
    ds = datasets.dataset_id(sf, skew)
    loc = datasets.locations(ds)
    started = time.time()
    if loc["folder"].exists():
        shutil.rmtree(loc["folder"])
    loc["folder"].mkdir(parents=True)
    t0 = time.time()
    duck = duckdb.connect(str(loc["oracle"]))
    build(duck, sf, skew)
    print(f"[{ds}] generated Ironleaf Hardware data in {time.time() - t0:.1f}s")

    t0 = time.time()
    load_pg(duck, loc["pg_db"], PG_TABLES, PRIMARY_KEYS)
    print(f"[{ds}] PostgreSQL {loc['pg_db']} loaded ({', '.join(PG_TABLES)}) in {time.time() - t0:.1f}s")
    t0 = time.time()
    load_mongo(duck, loc["mongo_db"], MONGO_TABLES, MONGO_INDEXES)
    print(f"[{ds}] MongoDB {loc['mongo_db']} loaded ({', '.join(MONGO_TABLES)}) in {time.time() - t0:.1f}s")
    t0 = time.time()
    write_csv(duck, loc["csv"], CSV_TABLES)
    write_xml(duck, loc["xml"], XML_TABLES, {"product_suppliers": "offer"},
              {"product_suppliers": ["product_id", "supplier_id"]})
    print(f"[{ds}] CSV and XML files written in {time.time() - t0:.1f}s")
    rows = {t: duck.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in PG_TABLES + MONGO_TABLES + CSV_TABLES + XML_TABLES}
    duck.close()
    loc["manifest"].write_text(json.dumps({
        "id": ds, "sf": sf, "skew": skew, "rows": rows, "total_rows": sum(rows.values()),
        "loaded_at": time.time(), "load_seconds": round(time.time() - started, 1),
        "postgres": loc["pg_db"], "mongodb": loc["mongo_db"],
    }, indent=1))
    if datasets.active() is None or not (datasets.ACTIVE_FILE.exists()):
        datasets.set_active(ds)
    print(f"[{ds}] done in {time.time() - started:.1f}s. Make it active with: uv run python -m fedq.demo {ds}")
    return ds


def load_shop() -> None:
    """The worked example from the project brief."""
    duck = duckdb.connect()
    duck.execute("CREATE TABLE customers (customer_id INTEGER, name VARCHAR, city VARCHAR)")
    duck.execute("INSERT INTO customers VALUES (101,'Ravi','Bengaluru'),(102,'Arun','Chennai'),"
                 "(103,'Meera','Bengaluru'),(104,'Kiran','Mumbai')")
    duck.execute("CREATE TABLE orders (order_id VARCHAR, customer_id INTEGER, product_id VARCHAR, amount INTEGER)")
    duck.execute("INSERT INTO orders VALUES ('O1',101,'P1',5000),('O2',102,'P2',3000),('O3',101,'P2',2000),"
                 "('O4',104,'P1',4500)")
    duck.execute("CREATE TABLE products (product_id VARCHAR, product VARCHAR, category VARCHAR)")
    duck.execute("INSERT INTO products VALUES ('P1','Laptop','Computers'),('P2','Monitor','Displays')")
    load_pg(duck, "fedq_shop", ["customers"], {"customers": ["customer_id"]})
    load_mongo(duck, "fedq_shop", ["orders"], {"orders": [["customer_id"]]})
    write_csv(duck, DATA / "csv_shop", ["products"])
    print("shop example loaded: PostgreSQL fedq_shop.customers, MongoDB fedq_shop.orders, CSV data/csv_shop")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sf", type=float, nargs="*", help="scale factor(s) (TPC-H rows), e.g. 0.01 0.1 1")
    ap.add_argument("--skew", type=float, default=0.0,
                    help="power-law skew exponent for customers on orders and products on lines (e.g. 3); 0 = uniform")
    ap.add_argument("--shop", action="store_true", help="load the brief's small customers/orders/products example")
    args = ap.parse_args()
    if args.sf is None and not args.shop:
        ap.error("give --sf and/or --shop")
    if args.shop:
        load_shop()
    for sf in args.sf or []:
        load_ironleaf(sf, args.skew)
