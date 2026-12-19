"""Benchmark runner (docs/04-evaluation.md).

Runs every workload query under every variant (the three strategies plus ablations of the
optimised one), with warm-up runs and repetitions, checks each result against the DuckDB
oracle, and summarises time and data movement. Used by bench/run.py and the Benchmark Lab page.
"""

from __future__ import annotations

import json
import platform
import statistics
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from fedq.engine import Engine, RunOptions
from fedq.oracle import compare, oracle_rows

ROOT = Path(__file__).resolve().parents[2]
WORKLOAD = ROOT / "bench" / "workload"
RESULTS = ROOT / "bench" / "results"

# simulated networks: latency (ms) and bandwidth (MB/s) per source kind
NETWORK_PROFILES: dict[str, dict] = {
    "local": {"label": "Local (no simulation)", "default": (0, 0)},
    "lan": {"label": "LAN: 1 ms, 1 GB/s", "default": (1, 1000)},
    "wan": {"label": "WAN: 30 ms, 20 MB/s", "default": (30, 20)},
    "mixed": {"label": "Mixed: PostgreSQL on LAN, MongoDB on WAN, files on a slow share",
              "default": (1, 1000),
              "by_kind": {"postgres": (1, 1000), "mongodb": (30, 20), "csv": (50, 10), "xml": (50, 10)}},
}


def profile_override(name: str) -> dict[str, tuple[float, float]] | None:
    p = NETWORK_PROFILES.get(name)
    if p is None:
        raise ValueError(f"unknown network profile '{name}'")
    kinds = ("postgres", "mongodb", "csv", "xml")
    return {k: p.get("by_kind", {}).get(k, p["default"]) for k in kinds}


@dataclass(frozen=True)
class Variant:
    id: str
    label: str
    strategy: str
    overrides: dict = field(default_factory=dict)


VARIANTS = {v.id: v for v in [
    Variant("baseline_full", "Baseline 1: fetch everything", "baseline_full"),
    Variant("baseline_pushdown", "Baseline 2: filter pushdown", "baseline_pushdown"),
    Variant("optimized", "Optimised", "optimized"),
    Variant("opt_no_semijoin", "Optimised without semi-joins", "optimized", {"semijoin": False}),
    Variant("opt_no_aggregate", "Optimised without GROUP BY pushdown", "optimized", {"aggregate_pushdown": False}),
    Variant("opt_greedy", "Optimised, greedy join order (GOO)", "optimized", {"join_algorithm": "goo"}),
]}
DEFAULT_VARIANTS = ["baseline_full", "baseline_pushdown", "optimized"]


def load_workload(names: list[str] | None = None) -> dict[str, str]:
    out = {}
    for f in sorted(WORKLOAD.glob("*.sql")):
        if not names or f.stem in names:
            out[f.stem] = f.read_text()
    return out


def describe(sql: str) -> str:
    """First comment line of a workload file, used as its title."""
    for line in sql.splitlines():
        line = line.strip()
        if line.startswith("--"):
            return line.lstrip("- ").strip()
    return ""


@dataclass
class BenchConfig:
    queries: list[str] | None = None
    variants: list[str] = field(default_factory=lambda: list(DEFAULT_VARIANTS))
    profile: str = "lan"
    repetitions: int = 3
    warmup: int = 1
    timeout_s: float = 120.0
    check_oracle: bool = True


def _summary(runs: list[dict]) -> dict:
    times = sorted(r["total_ms"] for r in runs)
    last = runs[-1]
    p90 = times[min(len(times) - 1, round(0.9 * (len(times) - 1)))]
    return {
        "median_ms": round(statistics.median(times), 3), "min_ms": round(times[0], 3),
        "max_ms": round(times[-1], 3), "p90_ms": round(p90, 3),
        "stdev_ms": round(statistics.stdev(times), 3) if len(times) > 1 else 0.0,
        "fetch_ms": round(statistics.median(r["fetch_ms"] for r in runs), 3),
        "network_ms": round(statistics.median(r["network_ms"] for r in runs), 3),
        "execute_ms": round(statistics.median(r["execute_ms"] for r in runs), 3),
        "optimizer_ms": round(statistics.median((r.get("optimizer_ms") or 0) for r in runs), 3),
        "rows_transferred": last["rows_transferred"], "bytes_transferred": last["bytes_transferred"],
        "semijoin_bytes_sent": last.get("semijoin_bytes_sent", 0),
        "memory_estimate_bytes": last.get("memory_estimate_bytes", 0),
        "intermediate_rows_max": last.get("intermediate_rows_max", 0),
        "fragments": len(last.get("fragments", [])), "result_rows": last.get("result_rows", 0),
    }


class BenchmarkRun:
    """One benchmark: queries × variants × repetitions. Thread-safe progress for the API."""

    def __init__(self, engine: Engine, config: BenchConfig):
        unknown = [v for v in config.variants if v not in VARIANTS]
        if unknown:
            raise ValueError(f"unknown variant(s): {', '.join(unknown)}")
        self.engine = engine
        self.config = config
        self.workload = load_workload(config.queries)
        if not self.workload:
            raise ValueError("no workload queries selected")
        self.network = profile_override(config.profile)
        from fedq import datasets as dsets

        active = dsets.active()
        self.dataset = next((d for d in dsets.available() if d["id"] == active), {})
        self.id = time.strftime("bench_%Y%m%d_%H%M%S")
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.status = "pending"
        self.error: str | None = None
        self.cells: list[dict] = []
        self.total = len(self.workload) * len(config.variants)
        self.current: str | None = None
        self.started_at = time.time()
        self.finished_at: float | None = None

    def options(self, v: Variant) -> RunOptions:
        return RunOptions(network=self.config.profile != "local", timeout_s=self.config.timeout_s,
                          network_override=self.network, **v.overrides)

    def run(self, on_progress: Callable[[BenchmarkRun], None] | None = None) -> dict:
        self.status = "running"
        try:
            for qname, sql in self.workload.items():
                expected = None
                if self.config.check_oracle:
                    try:
                        expected = oracle_rows(sql)
                    except Exception:  # noqa: BLE001 - no oracle: run unchecked
                        expected = None
                ordered = "order by" in sql.lower()
                for vid in self.config.variants:
                    if self.cancel.is_set():
                        self.status = "cancelled"
                        return self.result()
                    v = VARIANTS[vid]
                    self.current = f"{qname} · {v.label}"
                    cell = self._measure(qname, sql, v, expected, ordered)
                    with self.lock:
                        self.cells.append(cell)
                    if on_progress:
                        on_progress(self)
            self.status = "done"
        except Exception as e:  # noqa: BLE001
            self.status, self.error = "error", f"{type(e).__name__}: {e}"
        finally:
            self.current = None
            self.finished_at = time.time()
        return self.result()

    def _measure(self, qname: str, sql: str, v: Variant, expected, ordered: bool) -> dict:
        cell = {"query": qname, "variant": v.id, "strategy": v.strategy}
        opts = self.options(v)
        runs = []
        try:
            for i in range(self.config.warmup + self.config.repetitions):
                r = self.engine.run(sql, v.strategy, opts, cancel=self.cancel, log=False)
                if i >= self.config.warmup:
                    runs.append(r.metrics)
            cell.update(_summary(runs))
            cell["runs_ms"] = [round(x["total_ms"], 3) for x in runs]
            if expected is not None:
                ok, msg = compare(expected, r.rows, ordered=ordered)
                cell["correct"], cell["check"] = ok, msg
            else:
                cell["correct"], cell["check"] = None, "no oracle"
            plan = r.plan or {}
            cell["join_algorithm"] = (plan.get("optimizer") or {}).get("algorithm")
            cell["plans_considered"] = r.metrics.get("plans_considered")
            cell["semijoins"] = len(plan.get("semijoins") or [])
            cell["notes"] = plan.get("notes", [])
        except Exception as e:  # noqa: BLE001
            cell["error"] = f"{type(e).__name__}: {e}"
            cell["correct"] = False
        return cell

    def progress(self) -> dict:
        with self.lock:
            return {"id": self.id, "status": self.status, "done": len(self.cells), "total": self.total,
                    "current": self.current, "error": self.error}

    def result(self) -> dict:
        with self.lock:
            cells = list(self.cells)
        return {
            "id": self.id, "status": self.status, "error": self.error,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "config": {**self.config.__dict__, "queries": list(self.workload)},
            "environment": {"python": platform.python_version(), "machine": platform.machine(),
                            "system": platform.system(), "scale_factor": self.scale_factor(),
                            "dataset": self.dataset.get("id"), "skew": self.dataset.get("skew", 0),
                            "calibrated": self.engine_constants_calibrated(),
                            "network": NETWORK_PROFILES[self.config.profile]["label"]},
            "queries": {q: describe(s) for q, s in self.workload.items()},
            "variants": {vid: VARIANTS[vid].label for vid in self.config.variants},
            "cells": cells,
            "summary": summarise(cells, self.config.variants),
        }

    def engine_constants_calibrated(self) -> bool:
        from fedq.optimizer.cost import load_constants

        return load_constants().calibrated

    def scale_factor(self) -> float | None:
        """TPC-H has 150,000 customers per unit of scale factor."""
        if self.dataset.get("sf"):
            return self.dataset["sf"]
        for t in self.engine.catalog.list_tables():
            if t.name == "customers" and t.row_count:
                return round(t.row_count / 150_000, 3)
        return None

    def save(self) -> Path:
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / f"{self.id}.json"
        path.write_text(json.dumps(self.result(), indent=1, default=str))
        return path


def summarise(cells: list[dict], variants: list[str]) -> dict:
    """Per variant: total time, total data moved, geometric-mean speed-up over Baseline 1."""
    by = {(c["query"], c["variant"]): c for c in cells if "error" not in c}
    out = {}
    for vid in variants:
        mine = [c for c in cells if c["variant"] == vid and "error" not in c]
        speedups, reductions = [], []
        for c in mine:
            base = by.get((c["query"], "baseline_full"))
            if base and c["median_ms"] > 0:
                speedups.append(base["median_ms"] / c["median_ms"])
            if base and c["bytes_transferred"] > 0:
                reductions.append(base["bytes_transferred"] / c["bytes_transferred"])
        out[vid] = {
            "queries": len(mine), "correct": sum(1 for c in mine if c.get("correct")),
            "errors": sum(1 for c in cells if c["variant"] == vid and "error" in c),
            "total_ms": round(sum(c["median_ms"] for c in mine), 3),
            "rows_transferred": sum(c["rows_transferred"] for c in mine),
            "bytes_transferred": sum(c["bytes_transferred"] for c in mine),
            "geomean_speedup": round(statistics.geometric_mean(speedups), 3) if speedups else None,
            "geomean_bytes_reduction": round(statistics.geometric_mean(reductions), 3) if reductions else None,
        }
    return out


def list_results() -> list[dict]:
    out = []
    for p in sorted(RESULTS.glob("bench_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        out.append({"id": d["id"], "status": d["status"], "started_at": d["started_at"],
                    "dataset": d["environment"].get("dataset"),
                    "profile": d["config"]["profile"], "variants": list(d["variants"]),
                    "queries": len(d["queries"]), "repetitions": d["config"]["repetitions"],
                    "scale_factor": d["environment"].get("scale_factor")})
    return out


def load_result(rid: str) -> dict | None:
    if not rid.startswith("bench_") or "/" in rid or ".." in rid:
        return None
    p = RESULTS / f"{rid}.json"
    return json.loads(p.read_text()) if p.exists() else None
