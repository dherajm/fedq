"""Side-by-side Ironleaf datasets (one per scale factor / skew), one of them active.

bench/load_data.py writes each dataset to its own PostgreSQL database, MongoDB database, CSV and
XML folder and DuckDB oracle, and records a manifest. The catalogue holds one dataset at a time
(the tables share names); use_dataset() re-points the four demo sources, rediscovers and
re-analyses them, so switching takes seconds instead of a reload.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
DATASETS = DATA / "datasets"
ACTIVE_FILE = DATA / "active_dataset.txt"


def dataset_id(sf: float, skew: float = 0.0) -> str:
    return f"sf{sf:g}" + (f"-skew{skew:g}" if skew else "")


def slug(ds: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", ds.lower())


def locations(ds: str) -> dict:
    folder = DATASETS / ds
    return {
        "folder": folder,
        "pg_db": f"fedq_crm_{slug(ds)}",
        "mongo_db": f"fedq_orders_{slug(ds)}",
        "csv": folder / "csv_catalog",
        "xml": folder / "xml_supply",
        "oracle": folder / "oracle.duckdb",
        "manifest": folder / "manifest.json",
    }


def source_configs(ds: str) -> dict[str, dict]:
    loc = locations(ds)
    return {
        "crm_pg": {"dsn": f"dbname={loc['pg_db']} user=fedq_reader", "schema": "public"},
        "orders_mongo": {"uri": "mongodb://localhost:27017", "database": loc["mongo_db"]},
        "catalog_csv": {"path": str(loc["csv"])},
        "supply_xml": {"path": str(loc["xml"])},
    }


def available() -> list[dict]:
    out = []
    for m in sorted(DATASETS.glob("*/manifest.json")):
        try:
            out.append(json.loads(m.read_text()))
        except (OSError, ValueError):
            continue
    out.sort(key=lambda d: (d.get("skew", 0), d.get("sf", 0)))
    return out


def active() -> str | None:
    if ACTIVE_FILE.exists():
        ds = ACTIVE_FILE.read_text().strip()
        if (DATASETS / ds / "manifest.json").exists():
            return ds
    sets = available()
    return sets[0]["id"] if sets else None


def set_active(ds: str) -> None:
    DATA.mkdir(exist_ok=True)
    ACTIVE_FILE.write_text(ds)


def oracle_path() -> Path:
    ds = active()
    return locations(ds)["oracle"] if ds else DATA / "oracle.duckdb"
