"""Fetch fragments from sources, in parallel, ordered by a priority queue (A6).

Policies (priority = estimated fragment cost):
  fifo  plan order
  sjf   shortest job first     — lowest average completion time
  lpt   longest job first      — good makespan on k workers (≤ 4/3 − 1/(3k) × optimal)
Fragments that depend on others (semi-join reduction) become ready when their
dependencies finish — Kahn's algorithm over the fragment DAG.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from fedq.algorithms.heap import BinaryHeap
from fedq.connectors.base import Connector
from fedq.executor.operators import FragmentResult
from fedq.types import row_bytes

POLICIES = ("fifo", "sjf", "lpt")


@dataclass
class FetchTask:
    leaf: FragmentResult
    deps: list[str] = field(default_factory=list)  # fragment ids that must finish first
    before_start: Callable[[FetchTask, dict], None] | None = None  # e.g. inject semi-join keys


class Cancelled(Exception):
    pass


class Scheduler:
    def __init__(self, connectors: dict[int, Connector], workers: int = 4, policy: str = "lpt",
                 network: bool = True, batch_size: int = 2048, check: Callable[[], None] = lambda: None):
        if policy not in POLICIES:
            raise ValueError(f"unknown scheduling policy '{policy}'")
        self.connectors = connectors
        self.workers = max(1, workers)
        self.policy = policy
        self.network = network
        self.batch_size = batch_size
        self.check = check
        self.timeline: list[dict] = []
        self._t0 = 0.0
        self._lock = threading.Lock()
        self._worker_ids: dict[int, int] = {}

    def _priority(self, task: FetchTask, order: int):
        cost = task.leaf.est_cost or 0.0
        if self.policy == "sjf":
            return (cost, order)
        if self.policy == "lpt":
            return (-cost, order)
        return (order,)

    def _fetch(self, task: FetchTask, done: dict) -> None:
        leaf = task.leaf
        frag = leaf.fragment
        if task.before_start:
            task.before_start(task, done)
        conn = self.connectors[frag.source.id]
        if task.before_start:  # native query may have changed (semi-join keys)
            leaf.native = conn.translate(frag)
        src = frag.source
        simulate = self.network and (src.latency_ms > 0 or src.bandwidth_mbps > 0)
        worker = self._worker_ids.setdefault(threading.get_ident(), len(self._worker_ids))
        start = time.perf_counter()
        sim_ms = 0.0
        if simulate and src.latency_ms > 0:
            time.sleep(src.latency_ms / 1000)
            sim_ms += src.latency_ms
        sent = (leaf.semijoin or {}).get("bytes_sent", 0)
        if simulate and sent and src.bandwidth_mbps > 0:  # semi-join keys travel to the source first
            delay = sent / (src.bandwidth_mbps * 1_000_000)
            time.sleep(delay)
            sim_ms += delay * 1000
        rows: list[tuple] = []
        nbytes = 0
        batches = 0
        first_row_ms = None
        for batch in conn.execute(frag, self.batch_size):
            self.check()
            b = sum(row_bytes(r) for r in batch)
            nbytes += b
            batches += 1
            rows.extend(batch)
            if first_row_ms is None:
                first_row_ms = (time.perf_counter() - start) * 1000
            if simulate and src.bandwidth_mbps > 0:
                delay = b / (src.bandwidth_mbps * 1_000_000)
                time.sleep(delay)
                sim_ms += delay * 1000
        end = time.perf_counter()
        leaf.rows = rows
        leaf.fetch = {
            "rows": len(rows), "bytes": nbytes, "batches": batches,
            "time_ms": round((end - start) * 1000, 3), "network_ms": round(sim_ms, 3),
            "first_row_ms": round(first_row_ms or 0.0, 3), "worker": worker,
        }
        with self._lock:
            self.timeline.append({
                "fragment": frag.id, "source": src.name, "source_kind": src.kind, "worker": worker,
                "start_ms": round((start - self._t0) * 1000, 3), "end_ms": round((end - self._t0) * 1000, 3),
                "rows": len(rows), "bytes": nbytes, "waits_for": list(task.deps),
            })

    def run(self, tasks: list[FetchTask]) -> None:
        self._t0 = time.perf_counter()
        by_id = {t.leaf.fragment.id: t for t in tasks}
        indeg = {fid: len(t.deps) for fid, t in by_id.items()}
        children: dict[str, list[str]] = {fid: [] for fid in by_id}
        for fid, t in by_id.items():
            for d in t.deps:
                children[d].append(fid)
        order = {t.leaf.fragment.id: i for i, t in enumerate(tasks)}
        ready = BinaryHeap()
        for fid, d in indeg.items():
            if d == 0:
                ready.push(fid, self._priority(by_id[fid], order[fid]))
        done: dict[str, FragmentResult] = {}

        if self.workers == 1:
            while len(ready):
                fid, _ = ready.pop()
                self._fetch(by_id[fid], done)
                done[fid] = by_id[fid].leaf
                for c in children[fid]:
                    indeg[c] -= 1
                    if indeg[c] == 0:
                        ready.push(c, self._priority(by_id[c], order[c]))
        else:
            with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="fedq-fetch") as pool:
                running: dict[Future, str] = {}
                while len(ready) or running:
                    while len(ready) and len(running) < self.workers:
                        fid, _ = ready.pop()
                        running[pool.submit(self._fetch, by_id[fid], done)] = fid
                    finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
                    for f in finished:
                        fid = running.pop(f)
                        try:
                            f.result()
                        except BaseException:
                            for other in running:
                                other.cancel()
                            raise
                        done[fid] = by_id[fid].leaf
                        for c in children[fid]:
                            indeg[c] -= 1
                            if indeg[c] == 0:
                                ready.push(c, self._priority(by_id[c], order[c]))
        if len(done) != len(by_id):
            raise RuntimeError("fragment dependencies contain a cycle")
