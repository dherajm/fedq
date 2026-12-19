"""FedQ engine: parse → bind → plan → fetch (scheduler) → execute → metrics."""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from fedq.algorithms.bloom import BloomFilter
from fedq.catalog.store import Catalog, SourceInfo
from fedq.connectors.base import Connector, ConnectorError
from fedq.connectors.registry import make_connector
from fedq.executor import operators as op
from fedq.executor.scheduler import FetchTask, Scheduler
from fedq.planner.planner import SJ_BLOOM_FP, SJ_MAX_EXACT_KEYS, PhysicalPlan, Planner, PlanOptions, SemiJoin
from fedq.sql.binder import Binder, QueryError
from fedq.types import DataType, value_bytes

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CATALOG = Path(os.environ.get("FEDQ_CATALOG", ROOT / "data" / "fedq_catalog.db"))


@dataclass
class RunOptions:
    workers: int = 4
    policy: str = "lpt"
    network: bool = True  # apply each source's simulated latency / bandwidth
    timeout_s: float = 300.0
    join_algorithm: str | None = None
    semijoin: bool = True  # optimized strategy only; False switches semi-join reduction off
    aggregate_pushdown: bool = True  # optimized strategy only
    # benchmark network profile: source kind -> (latency ms, bandwidth MB/s), replacing each source's own
    network_override: dict[str, tuple[float, float]] | None = None
    batch_size: int = 2048


@dataclass
class QueryResult:
    id: str
    sql: str
    strategy: str
    columns: list[dict]
    rows: list[tuple]
    plan: dict
    metrics: dict
    options: dict = field(default_factory=dict)


class Timeout(Exception):
    pass


def _walk(node: op.Operator):
    yield node
    for c in node.children:
        yield from _walk(c)


def _semijoin_hook(sj: SemiJoin):
    """Runs just before the consumer fragment is fetched: collect the producer's distinct join keys
    and attach them to the consumer as an IN-list or a Bloom filter."""
    def before_start(task: FetchTask, done: dict) -> None:
        producer = done[sj.producer.fragment.id]
        i = producer.schema.index(sj.producer_col)
        keys = list({r[i] for r in producer.rows if r[i] is not None})
        info = task.leaf.semijoin
        info["keys"] = len(keys)
        if sj.bloom:
            bf = BloomFilter.for_capacity(len(keys), SJ_BLOOM_FP)
            for k in keys:
                bf.add(k)
            task.leaf.fragment.semijoin = (sj.consumer_col, bf)
            info["bytes_sent"] = bf.size_bytes
        elif len(keys) > SJ_MAX_EXACT_KEYS:
            info["skipped"] = f"{len(keys):,} keys is more than the {SJ_MAX_EXACT_KEYS:,} limit; fetched unreduced"
            info["bytes_sent"] = 0
        else:
            keys.sort(key=lambda v: (str(type(v)), v))
            task.leaf.fragment.semijoin = (sj.consumer_col, keys)
            info["bytes_sent"] = sum(value_bytes(k) for k in keys)
    return before_start


class Engine:
    def __init__(self, catalog: Catalog | None = None):
        self.catalog = catalog or Catalog(DEFAULT_CATALOG)
        self._connectors: dict[tuple, Connector] = {}

    # ------------------------------------------------------------ connectors
    def connector(self, source: SourceInfo) -> Connector:
        key = (source.id, source.kind, repr(sorted(source.config.items())), source.latency_ms, source.bandwidth_mbps)
        conn = self._connectors.get(key)
        if conn is None:
            conn = make_connector(source)
            self._connectors[key] = conn
        conn.source = source
        return conn

    def connectors_for(self, plan_sources: list[SourceInfo]) -> dict[int, Connector]:
        return {s.id: self.connector(s) for s in plan_sources}

    # ------------------------------------------------------------ planning
    def plan(self, sql: str, strategy: str, options: RunOptions) -> tuple[PhysicalPlan, dict]:
        t0 = time.perf_counter()
        bq = Binder(self.catalog).bind(sql)
        if options.network_override:
            for t in bq.tables:
                lat, bw = options.network_override.get(t.source.kind, (t.source.latency_ms, t.source.bandwidth_mbps))
                t.source = replace(t.source, latency_ms=lat, bandwidth_mbps=bw)
        t1 = time.perf_counter()
        connectors = self.connectors_for([t.source for t in bq.tables])
        planner = Planner(connectors)
        plan = planner.plan(bq, strategy, PlanOptions(join_algorithm=options.join_algorithm,
                                                      semijoin=options.semijoin,
                                                      aggregate_pushdown=options.aggregate_pushdown))
        t2 = time.perf_counter()
        timings = {"bind_ms": round((t1 - t0) * 1000, 3), "plan_ms": round((t2 - t1) * 1000, 3)}
        plan.optimizer.setdefault("time_ms", timings["plan_ms"])
        return plan, timings

    def explain(self, sql: str, strategy: str = "optimized", options: RunOptions | None = None) -> dict:
        options = options or RunOptions()
        plan, timings = self.plan(sql, strategy, options)
        d = plan.to_dict()
        d["timings"] = timings
        return d

    # ------------------------------------------------------------ execution
    def run(self, sql: str, strategy: str = "optimized", options: RunOptions | None = None,
            cancel=None, log: bool = True) -> QueryResult:
        options = options or RunOptions()
        qid = uuid.uuid4().hex[:12]
        started = time.time()
        t_start = time.perf_counter()
        deadline = t_start + options.timeout_s

        def check():
            if cancel is not None and cancel.is_set():
                raise Timeout("query was cancelled")
            if time.perf_counter() > deadline:
                raise Timeout(f"query exceeded the {options.timeout_s:g} s time limit")

        plan = None
        try:
            plan, timings = self.plan(sql, strategy, options)
            for node in _walk(plan.root):
                node.check = check
            connectors = self.connectors_for([leaf.fragment.source for leaf in plan.leaves])
            sched = Scheduler(connectors, options.workers, options.policy, options.network,
                              options.batch_size, check)
            t_fetch = time.perf_counter()
            sched.run(self._fetch_tasks(plan))
            t_exec = time.perf_counter()
            rows = [r for b in plan.root.batches() for r in b]
            t_end = time.perf_counter()
        except (QueryError, ConnectorError, op.ExecutionError, Timeout, ValueError) as e:
            err = e.to_dict() if isinstance(e, QueryError) else {
                "message": str(e), "kind": "timeout" if isinstance(e, Timeout) else "execution"}
            if log:
                self.catalog.log_query({
                    "id": qid, "sql": sql, "strategy": strategy, "status": "error", "error": err["message"],
                    "started_at": started, "duration_ms": (time.perf_counter() - t_start) * 1000,
                    "plan": plan.to_dict() if plan else None,
                })
            if isinstance(e, QueryError):
                raise
            raise QueryError(err["message"], err["kind"]) from e

        metrics = self._metrics(plan, sched, timings, t_start, t_fetch, t_exec, t_end, len(rows))
        plan_dict = plan.to_dict()
        plan_dict["timeline"] = sorted(sched.timeline, key=lambda x: x["start_ms"])
        types = self._output_types(plan, rows)
        result = QueryResult(qid, sql, strategy, [{"name": n, "type": t} for n, t in zip(plan.output_names, types)],
                             rows, plan_dict, metrics, asdict(options))
        if log:
            self.catalog.log_query({
                "id": qid, "sql": sql, "strategy": strategy, "status": "ok", "row_count": len(rows),
                "duration_ms": metrics["total_ms"], "plan": plan_dict, "metrics": metrics, "started_at": started,
            })
        return result

    @staticmethod
    def _fetch_tasks(plan: PhysicalPlan) -> list[FetchTask]:
        by_consumer = {sj.consumer.fragment.id: sj for sj in plan.semijoins}
        tasks = []
        for leaf in plan.leaves:
            sj = by_consumer.get(leaf.fragment.id)
            if sj is None:
                tasks.append(FetchTask(leaf))
            else:
                tasks.append(FetchTask(leaf, [sj.producer.fragment.id], _semijoin_hook(sj)))
        return tasks

    @staticmethod
    def _output_types(plan: PhysicalPlan, rows: list[tuple]) -> list[str]:
        types = []
        for i, (_, e) in enumerate(plan.bq.select):
            t = e.type
            if t in (DataType.NULL,) and rows:
                t = next((type(r[i]).__name__ for r in rows if r[i] is not None), "null")
                types.append(t)
                continue
            types.append(t.value)
        return types

    @staticmethod
    def _metrics(plan, sched, timings, t_start, t_fetch, t_exec, t_end, n_rows) -> dict:
        frags = []
        for leaf in plan.leaves:
            f = leaf.fetch
            frags.append({"fragment": leaf.fragment.id, "source": leaf.fragment.source.name,
                          "source_kind": leaf.fragment.source.kind,
                          "tables": [t.table.name for t in leaf.fragment.tables],
                          "est_rows": leaf.est_rows, **f})
        engine_ops = [n for n in _walk(plan.root) if not isinstance(n, op.FragmentResult)]
        inter = [n.rows_out for n in engine_ops if isinstance(n, (op.HashJoin, op.CrossJoin, op.Filter))]
        materialised = sum(f.get("bytes", 0) for f in frags)
        peak_op = max((n.peak_bytes for n in engine_ops), default=0)
        return {
            **timings,
            "fetch_ms": round((t_exec - t_fetch) * 1000, 3),
            "execute_ms": round((t_end - t_exec) * 1000, 3),
            "total_ms": round((t_end - t_start) * 1000, 3),
            "network_ms": round(sum(f.get("network_ms", 0) for f in frags), 3),
            "rows_transferred": sum(f.get("rows", 0) for f in frags),
            "bytes_transferred": sum(f.get("bytes", 0) for f in frags),
            "semijoin_bytes_sent": sum((leaf.semijoin or {}).get("bytes_sent", 0) for leaf in plan.leaves),
            "fragments": frags,
            "intermediate_rows_max": max(inter, default=0),
            "intermediate_rows_sum": sum(inter),
            "memory_estimate_bytes": materialised + peak_op,
            "optimizer_ms": plan.optimizer.get("time_ms"),
            "plans_considered": plan.optimizer.get("plans_considered"),
            "result_rows": n_rows,
            "workers": sched.workers, "policy": sched.policy,
        }
