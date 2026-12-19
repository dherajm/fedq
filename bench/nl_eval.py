"""Evaluate local models on English -> SQL over the Ironleaf demo catalogue.

For each question: ask the assistant (which may use one repair round), run the generated SQL
through FedQ, run the hand-written reference SQL on the DuckDB oracle, and compare results.
A result counts as correct when it contains the reference columns (extra columns are allowed,
row order is ignored), which is the usual "execution accuracy" for text-to-SQL.

Usage (from backend/, Ollama running):
    uv run python ../bench/nl_eval.py qwen2.5-coder:1.5b qwen2.5-coder:3b
"""

from __future__ import annotations

import itertools
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from fedq.engine import Engine, RunOptions
from fedq.nl.assistant import Assistant, warm
from fedq.oracle import compare, oracle_rows

# (difficulty, question, reference SQL)
QUESTIONS = [
    ("easy", "How many customers do we have?", "SELECT COUNT(*) FROM customers"),
    ("easy", "List the names of customers in Bengaluru.", "SELECT name FROM customers WHERE city = 'Bengaluru'"),
    ("easy", "How many customers are in each segment?", "SELECT segment, COUNT(*) FROM customers GROUP BY segment"),
    ("easy", "What are the 5 most expensive products? Show name and list price.",
     "SELECT name, list_price FROM products ORDER BY list_price DESC LIMIT 5"),
    ("easy", "How many orders were placed in 2023?",
     "SELECT COUNT(*) FROM orders WHERE order_date >= DATE '2023-01-01' AND order_date < DATE '2024-01-01'"),
    ("easy", "How many orders are still open?", "SELECT COUNT(*) FROM orders WHERE status = 'Open'"),
    ("easy", "How many customers have a negative account balance?",
     "SELECT COUNT(*) FROM customers WHERE account_balance < 0"),
    ("easy", "What is the average discount on order lines with more than 40 units?",
     "SELECT AVG(discount) FROM order_items WHERE quantity > 40"),
    ("easy", "How many order lines were received later than promised?",
     "SELECT COUNT(*) FROM order_items WHERE receipt_date > commit_date"),
    ("easy", "Which green plumbing products do we sell?",
     "SELECT name FROM products WHERE color = 'Green' AND category = 'Plumbing'"),
    ("medium", "Net revenue per shipping mode.",
     "SELECT ship_mode, SUM(gross_amount * (1 - discount)) FROM order_items GROUP BY ship_mode"),
    ("medium", "Which sales rep took the most orders?",
     "SELECT sales_rep, COUNT(*) AS n FROM orders GROUP BY sales_rep ORDER BY n DESC LIMIT 1"),
    ("medium", "How many suppliers are there in each country? Show the country name.",
     "SELECT co.name, COUNT(*) FROM suppliers s JOIN countries co ON s.country_id = co.country_id GROUP BY co.name"),
    ("medium", "Which suppliers are based in Germany?",
     "SELECT s.name FROM suppliers s JOIN countries co ON s.country_id = co.country_id WHERE co.name = 'Germany'"),
    ("medium", "Which countries have more than 70 customers?",
     ("SELECT co.name FROM customers c JOIN countries co ON c.country_id = co.country_id "
     "GROUP BY co.name HAVING COUNT(*) > 70")),
    ("medium", "Average customer account balance per region.",
     ("SELECT r.name, AVG(c.account_balance) FROM customers c JOIN countries co ON c.country_id = co.country_id "
     "JOIN regions r ON co.region_id = r.region_id GROUP BY r.name")),
    ("medium", "Total value of orders per customer segment in 2022.",
     ("SELECT c.segment, SUM(o.total_price) FROM customers c JOIN orders o ON c.customer_id = o.customer_id "
     "WHERE o.order_date >= DATE '2022-01-01' AND o.order_date < DATE '2023-01-01' GROUP BY c.segment")),
    ("medium", "How many returned order lines are there per product category?",
     ("SELECT p.category, COUNT(*) FROM order_items i JOIN products p ON i.product_id = p.product_id "
     "WHERE i.return_status = 'Returned' GROUP BY p.category")),
    ("medium", "Top 10 brands by units sold.",
     ("SELECT p.brand, SUM(i.quantity) AS units FROM order_items i JOIN products p ON i.product_id = p.product_id "
     "GROUP BY p.brand ORDER BY units DESC LIMIT 10")),
    ("medium", "What is the average unit cost suppliers charge for brass products?",
     ("SELECT AVG(ps.unit_cost) FROM product_suppliers ps JOIN products p ON ps.product_id = p.product_id "
     "WHERE p.material = 'Brass'")),
    ("medium", "Total units in stock per supplier country.",
     ("SELECT co.name, SUM(ps.stock_qty) FROM product_suppliers ps JOIN suppliers s ON ps.supplier_id = s.supplier_id "
     "JOIN countries co ON s.country_id = co.country_id GROUP BY co.name")),
    ("hard", "Which customers from India placed urgent orders?",
     ("SELECT DISTINCT c.name FROM customers c JOIN orders o ON c.customer_id = o.customer_id "
     "JOIN countries co ON c.country_id = co.country_id WHERE co.name = 'India' AND o.priority = 'Urgent'")),
    ("hard", "Net revenue per customer country for order lines shipped by truck.",
     ("SELECT co.name, SUM(i.gross_amount * (1 - i.discount)) FROM customers c "
     "JOIN orders o ON c.customer_id = o.customer_id JOIN order_items i ON i.order_id = o.order_id "
     "JOIN countries co ON c.country_id = co.country_id WHERE i.ship_mode = 'Truck' GROUP BY co.name")),
    ("hard", "Net revenue per product category from customers in Europe, highest first.",
     ("SELECT p.category, SUM(i.gross_amount * (1 - i.discount)) AS rev FROM customers c "
     "JOIN countries co ON c.country_id = co.country_id JOIN regions r ON co.region_id = r.region_id "
     "JOIN orders o ON o.customer_id = c.customer_id JOIN order_items i ON i.order_id = o.order_id "
     "JOIN products p ON p.product_id = i.product_id WHERE r.name = 'Europe' GROUP BY p.category ORDER BY rev DESC")),
    ("hard", "For each supplier country, how many units of door hardware did they ship in 2024?",
     ("SELECT co.name, SUM(i.quantity) FROM order_items i JOIN suppliers s ON i.supplier_id = s.supplier_id "
     "JOIN countries co ON s.country_id = co.country_id JOIN products p ON p.product_id = i.product_id "
     "WHERE p.category = 'Door hardware' AND i.ship_date >= DATE '2024-01-01' AND i.ship_date < DATE '2025-01-01' "
     "GROUP BY co.name")),
]


def _same(gold: list[tuple], pred: list[tuple]) -> bool:
    if compare(gold, pred, ordered=False)[0]:
        return True
    # duplicates only: "which customers ..." answered with one row per order
    return compare(sorted(set(gold), key=repr), sorted(set(pred), key=repr), ordered=False)[0]


def contains_reference(gold: list[tuple], pred: list[tuple]) -> bool:
    """True if some choice of len(gold[0]) predicted columns reproduces the reference result
    (extra columns and repeated rows are allowed, row order is ignored)."""
    if not gold or not pred:
        return gold == pred
    if len(pred[0]) == len(gold[0]) and _same(gold, pred):
        return True
    if len(pred[0]) < len(gold[0]):
        return False
    for n, cols in enumerate(itertools.permutations(range(len(pred[0])), len(gold[0]))):
        if n > 5000:
            break
        if _same(gold, [tuple(r[i] for i in cols) for r in pred]):
            return True
    return False


def evaluate(model: str, engine: Engine) -> dict:
    asst = Assistant(engine.catalog, model=model, timeout_s=120)
    t0 = time.perf_counter()
    warm(model)
    load_ms = (time.perf_counter() - t0) * 1000
    out = []
    for diff, q, gold_sql in QUESTIONS:
        s = asst.suggest(q)
        correct, err = False, s.error
        if s.valid:
            try:
                res = engine.run(s.sql, "optimized", RunOptions(network=False), log=False)
                correct = contains_reference(oracle_rows(gold_sql), res.rows)
            except Exception as e:  # noqa: BLE001
                err = f"run failed: {e}"
        out.append({"difficulty": diff, "question": q, "sql": s.sql, "valid": s.valid, "correct": correct,
                    "attempts": s.attempts, "ms": s.ms, "model_ms": s.model_ms, "error": err,
                    "output_tokens": s.output_tokens})
        mark = "✓" if correct else ("✗" if s.valid else "!")
        print(f"  {mark} {s.ms:7.0f} ms  [{diff:6}] {q}", flush=True)
    return {"model": model, "load_ms": round(load_ms), "results": out}


def summary(r: dict) -> str:
    res = r["results"]
    lat = sorted(x["ms"] for x in res)
    by = {d: [x for x in res if x["difficulty"] == d] for d in ("easy", "medium", "hard")}
    acc = " ".join(f"{d} {sum(x['correct'] for x in v)}/{len(v)}" for d, v in by.items())
    return (f"{r['model']:22} correct {sum(x['correct'] for x in res):2}/{len(res)} ({acc}); "
            f"valid {sum(x['valid'] for x in res)}/{len(res)}; latency median {lat[len(lat)//2]:.0f} ms, "
            f"p90 {lat[int(len(lat)*0.9)]:.0f} ms, max {lat[-1]:.0f} ms; load {r['load_ms']} ms")


if __name__ == "__main__":
    engine = Engine()
    reports = []
    for m in sys.argv[1:]:
        print(f"== {m}")
        reports.append(evaluate(m, engine))
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    (out / "nl_eval.json").write_text(json.dumps(reports, indent=1, default=str))
    print()
    for r in reports:
        print(summary(r))
