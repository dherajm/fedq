"""Register the demo sources created by bench/load_data.py."""

from __future__ import annotations

import time

from fedq import datasets as dsets
from fedq.engine import ROOT, Engine

DEMO_SOURCES = {
    # Ironleaf Hardware (bench/dataset.py): CRM in PostgreSQL, web-shop orders in MongoDB,
    # product catalogue exported as CSV, supplier price lists received as XML.
    # configs come from the active dataset (fedq.datasets); see ironleaf_sources()
    "ironleaf": [("crm_pg", "postgres", None), ("orders_mongo", "mongodb", None),
                 ("catalog_csv", "csv", None), ("supply_xml", "xml", None)],
    "shop": [
        ("shop_pg", "postgres", {"dsn": "dbname=fedq_shop user=fedq_reader", "schema": "public"}),
        ("shop_mongo", "mongodb", {"uri": "mongodb://localhost:27017", "database": "fedq_shop"}),
        ("shop_csv", "csv", {"path": str(ROOT / "data" / "csv_shop")}),
    ],
}


# Business meaning of columns whose name alone is ambiguous. Stored in the catalogue (editable on the
# Catalogue page) and shown to the English-to-SQL assistant.
DESCRIPTIONS = {
    ("order_items", "gross_amount"): "quantity x list price, before discount and tax. "
                                      "Revenue (net revenue, sales) = gross_amount * (1 - discount)",
    ("order_items", "discount"): "fraction 0.00-0.10",
    ("order_items", "tax"): "fraction 0.00-0.08; not part of revenue",
    ("order_items", "return_status"): "Returned = sent back by the customer",
    ("order_items", "line_status"): "Shipped or still Open",
    ("order_items", "commit_date"): "date delivery was promised for; late if receipt_date > commit_date",
    ("orders", "total_price"): "order value including tax",
    ("orders", "sales_rep"): "employee who took the order",
    ("customers", "account_balance"): "credit balance in USD; negative = customer owes money",
    ("suppliers", "account_balance"): "balance in USD",
    ("products", "list_price"): "price per unit in USD",
    ("products", "product_line"): "Promo = promotional range",
    ("products", "size_mm"): "size in millimetres",
    ("product_suppliers", "stock_qty"): "units this supplier has in stock for this product",
    ("product_suppliers", "unit_cost"): "price per unit this supplier charges Ironleaf, USD",
}

# The shop example reuses the table name "orders"; it starts disabled so that unqualified
# Ironleaf queries stay unambiguous. Enable it (and disable orders_mongo) to run the brief's example,
# or write shop_mongo.orders.
ENABLED_BY_DEFAULT = {"ironleaf": True, "shop": False}


def register_demo(engine: Engine, datasets=("ironleaf", "shop"), ironleaf: str | None = None) -> list[str]:
    """Register (or re-point) the demo sources and discover their tables. `ironleaf` picks the
    Ironleaf dataset (default: the active one)."""
    done = []
    for ds in datasets:
        configs = {}
        if ds == "ironleaf":
            which = ironleaf or datasets_active()
            if which is None:
                raise RuntimeError("no Ironleaf dataset loaded: run bench/load_data.py --sf 0.01")
            configs = dsets.source_configs(which)
        for name, kind, cfg in DEMO_SOURCES[ds]:
            cfg = configs.get(name, cfg)
            src = engine.catalog.get_source(name)
            if src is None:
                src = engine.catalog.add_source(name, kind, cfg)
                if not ENABLED_BY_DEFAULT[ds]:
                    src = engine.catalog.update_source(src.id, enabled=False)
            elif src.config != cfg:
                src = engine.catalog.update_source(src.id, config=cfg)
            conn = engine.connector(src)
            engine.catalog.replace_tables(src.id, conn.discover())
            for t in engine.catalog.list_tables(source_id=src.id, include_disabled=True):
                for c in t.columns:
                    desc = DESCRIPTIONS.get((t.name, c.name))
                    if desc and not c.description:
                        engine.catalog.update_column(c.id, description=desc)
            done.append(name)
    return done


def datasets_active() -> str | None:
    return dsets.active()


def use_dataset(engine: Engine, ds: str, analyze: bool = True, log=print) -> dict:
    """Make `ds` the active Ironleaf dataset: re-point the four sources, rediscover, re-ANALYZE."""
    from fedq.catalog.stats import analyze_table

    if ds not in {d["id"] for d in dsets.available()}:
        raise ValueError(f"dataset '{ds}' is not loaded (bench/load_data.py)")
    t0 = time.perf_counter()
    names = register_demo(engine, ["ironleaf"], ironleaf=ds)
    dsets.set_active(ds)
    stats = []
    if analyze:
        for name in names:
            src = engine.catalog.get_source(name)
            conn = engine.connector(src)
            for t in engine.catalog.list_tables(source_id=src.id):
                stats.append(analyze_table(engine.catalog, conn, t))
                log(f"  analysed {name}.{t.name}: {stats[-1]['rows']:,} rows in {stats[-1]['time_ms'] / 1000:.1f}s")
    return {"dataset": ds, "sources": names, "analyzed": stats, "seconds": round(time.perf_counter() - t0, 1)}


if __name__ == "__main__":
    import sys

    eng = Engine()
    if len(sys.argv) > 1:  # python -m fedq.demo sf0.1  -> switch the active dataset
        print(use_dataset(eng, sys.argv[1])["seconds"], "s")
    else:
        print("registered:", register_demo(eng))
