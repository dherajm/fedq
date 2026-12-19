"""HTTP API (FastAPI). Run: uv run uvicorn fedq.api.app:app --reload --port 8000"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import threading
import time
from collections import OrderedDict
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from fedq import benchmark as bench
from fedq.benchmark import NETWORK_PROFILES
from fedq.catalog.stats import analyze_table
from fedq.catalog.store import SourceInfo
from fedq.connectors.base import CAPABILITY_LABELS, ConnectorError
from fedq.connectors.registry import CONFIG_FIELDS, KINDS, make_connector
from fedq.engine import ROOT, Engine, QueryResult, RunOptions
from fedq.executor.scheduler import POLICIES
from fedq.nl import assistant as nl
from fedq.optimizer.joinorder import ALGORITHMS
from fedq.planner.planner import STRATEGIES, STRATEGY_LABELS
from fedq.sql.binder import QueryError

engine = Engine()
app = FastAPI(title="FedQ — federated query engine", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])

PAGE = 500
RESULT_CACHE: OrderedDict[str, QueryResult] = OrderedDict()
RUNNING: dict[str, threading.Event] = {}
WORKLOAD = ROOT / "bench" / "workload"



# ------------------------------------------------------------------ helpers
def jsonable(v: Any):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


def rows_json(rows: list[tuple]) -> list[list]:
    return [[jsonable(v) for v in r] for r in rows]


def query_error(e: QueryError) -> HTTPException:
    return HTTPException(status_code=400, detail=e.to_dict())


def source_or_404(sid: int) -> SourceInfo:
    s = engine.catalog.get_source(sid)
    if s is None:
        raise HTTPException(404, {"message": f"source {sid} not found"})
    return s


def table_dict(t, with_stats=True) -> dict:
    return {
        "id": t.id, "name": t.name, "native_name": t.native_name, "source_id": t.source_id,
        "source": t.source_name, "source_kind": t.source_kind, "row_count": t.row_count,
        "avg_row_bytes": t.avg_row_bytes, "analyzed_at": t.analyzed_at, "indexes": t.indexes,
        "columns": [{"id": c.id, "name": c.name, "native_path": c.native_path, "type": c.type.value,
                     "nullable": c.nullable, "presence": c.presence, "hidden": c.hidden, "description": c.description,
                     **({"stats": c.stats} if with_stats else {})} for c in t.columns],
    }


def source_dict(s: SourceInfo) -> dict:
    d = s.public()
    tables = engine.catalog.list_tables(source_id=s.id, include_disabled=True)
    d["table_count"] = len(tables)
    d["total_rows"] = sum(t.row_count or 0 for t in tables)
    d["analyzed"] = bool(tables) and all(t.analyzed_at for t in tables)
    try:
        d["capabilities"] = make_connector(s).capabilities()
    except ConnectorError:
        d["capabilities"] = {}
    return d


def run_options(o: OptionsIn | None) -> RunOptions:
    o = o or OptionsIn()
    return RunOptions(workers=o.workers, policy=o.policy, network=o.network, timeout_s=o.timeout_s,
                      join_algorithm=o.join_algorithm or None, semijoin=o.semijoin)


def result_payload(r: QueryResult, offset=0, limit=PAGE) -> dict:
    return {"id": r.id, "strategy": r.strategy, "columns": r.columns, "row_count": len(r.rows),
            "rows": rows_json(r.rows[offset:offset + limit]), "offset": offset, "plan": r.plan,
            "metrics": r.metrics, "options": r.options}


def remember(r: QueryResult) -> None:
    RESULT_CACHE[r.id] = r
    while len(RESULT_CACHE) > 30:
        RESULT_CACHE.popitem(last=False)


# ------------------------------------------------------------------ models
class SourceIn(BaseModel):
    name: str
    kind: str
    config: dict[str, Any]
    latency_ms: float = 0
    bandwidth_mbps: float = 0


class SourceTestIn(BaseModel):
    kind: str
    config: dict[str, Any]


class SourcePatch(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    latency_ms: float | None = None
    bandwidth_mbps: float | None = None
    config: dict[str, Any] | None = None


class OptionsIn(BaseModel):
    workers: int = Field(4, ge=1, le=16)
    policy: str = "lpt"
    network: bool = True
    timeout_s: float = Field(300, gt=0, le=3600)
    join_algorithm: str | None = None
    semijoin: bool = True  # matches the engine default; False switches semi-join reduction off


class QueryIn(BaseModel):
    sql: str
    strategy: str = "optimized"
    options: OptionsIn | None = None
    client_id: str | None = None  # lets the UI cancel a running query
    check_oracle: bool = False


class CompareIn(BaseModel):
    sql: str
    options: OptionsIn | None = None
    strategies: list[str] = Field(default_factory=lambda: list(STRATEGIES))
    check_oracle: bool = True


class TablePatch(BaseModel):
    name: str


class ColumnPatch(BaseModel):
    name: str | None = None
    type: str | None = None
    hidden: bool | None = None
    description: str | None = None


class SavedQueryIn(BaseModel):
    name: str
    sql: str
    tags: str = ""


class ProfileIn(BaseModel):
    profile: str


# ------------------------------------------------------------------ meta
@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/meta")
def meta():
    return {
        "kinds": list(KINDS), "config_fields": CONFIG_FIELDS, "capability_labels": CAPABILITY_LABELS,
        "strategies": [{"id": k, "label": STRATEGY_LABELS[k]} for k in STRATEGIES],
        "join_algorithms": list(ALGORITHMS), "policies": list(POLICIES),
        "network_profiles": {k: v["label"] for k, v in NETWORK_PROFILES.items()},
    }


@app.get("/api/overview")
def overview():
    sources = [source_dict(s) for s in engine.catalog.list_sources()]
    return {"sources": sources, "recent": engine.catalog.history(8),
            "tables": sum(s["table_count"] for s in sources if s["enabled"]),
            "rows": sum(s["total_rows"] for s in sources if s["enabled"])}


# ------------------------------------------------------------------ sources
@app.get("/api/sources")
def list_sources():
    return [source_dict(s) for s in engine.catalog.list_sources()]


@app.post("/api/sources/test")
def test_source(body: SourceTestIn):
    if body.kind not in KINDS:
        raise HTTPException(400, {"message": f"unknown source type '{body.kind}'"})
    tmp = SourceInfo(0, "test", body.kind, body.config, True, 0, 0, time.time())
    try:
        conn = make_connector(tmp)
        info = conn.test()
        tables = conn.discover()
    except (ConnectorError, KeyError) as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # noqa: BLE001 — surface driver errors to the wizard
        return {"ok": False, "message": f"{type(e).__name__}: {e}"}
    return {**info, "tables": [{"name": t.name, "rows": t.row_count, "columns": len(t.columns)} for t in tables]}


@app.post("/api/sources")
def add_source(body: SourceIn):
    if engine.catalog.get_source(body.name):
        raise HTTPException(400, {"message": f"a source named '{body.name}' already exists"})
    if body.kind not in KINDS:
        raise HTTPException(400, {"message": f"unknown source type '{body.kind}'"})
    src = engine.catalog.add_source(body.name, body.kind, body.config, body.latency_ms, body.bandwidth_mbps)
    try:
        engine.catalog.replace_tables(src.id, engine.connector(src).discover())
    except ConnectorError as e:
        engine.catalog.delete_source(src.id)
        raise HTTPException(400, {"message": str(e)}) from e
    return source_dict(engine.catalog.get_source(src.id))


@app.get("/api/sources/{sid}")
def get_source(sid: int):
    s = source_or_404(sid)
    d = source_dict(s)
    d["tables"] = [table_dict(t, with_stats=False) for t in
                   engine.catalog.list_tables(source_id=sid, include_disabled=True)]
    return d


@app.get("/api/sources/{sid}/health")
def source_health(sid: int):
    s = source_or_404(sid)
    try:
        return engine.connector(s).test()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": str(e)}


@app.patch("/api/sources/{sid}")
def patch_source(sid: int, body: SourcePatch):
    source_or_404(sid)
    if body.name:
        other = engine.catalog.get_source(body.name)
        if other and other.id != sid:
            raise HTTPException(400, {"message": f"a source named '{body.name}' already exists"})
    s = engine.catalog.update_source(sid, **body.model_dump())
    return source_dict(s)


@app.delete("/api/sources/{sid}")
def delete_source(sid: int):
    source_or_404(sid)
    engine.catalog.delete_source(sid)
    return {"ok": True}


@app.post("/api/sources/{sid}/discover")
def discover(sid: int):
    s = source_or_404(sid)
    try:
        engine.catalog.replace_tables(sid, engine.connector(s).discover())
    except ConnectorError as e:
        raise HTTPException(400, {"message": str(e)}) from e
    return get_source(sid)


@app.post("/api/sources/{sid}/analyze")
def analyze(sid: int):
    s = source_or_404(sid)
    conn = engine.connector(s)
    out = []
    try:
        for t in engine.catalog.list_tables(source_id=sid, include_disabled=True):
            out.append(analyze_table(engine.catalog, conn, t))
    except ConnectorError as e:
        raise HTTPException(400, {"message": str(e)}) from e
    return {"tables": out}


@app.post("/api/settings/network-profile")
def apply_profile(body: ProfileIn):
    p = NETWORK_PROFILES.get(body.profile)
    if p is None:
        raise HTTPException(400, {"message": f"unknown profile '{body.profile}'"})
    for s in engine.catalog.list_sources():
        lat, bw = p.get("by_kind", {}).get(s.kind, p.get("default", (0, 0)))
        engine.catalog.update_source(s.id, latency_ms=lat, bandwidth_mbps=bw)
    return list_sources()


@app.post("/api/demo/register")
def demo_register():
    from fedq.demo import register_demo

    try:
        names = register_demo(engine)
    except Exception as e:
        raise HTTPException(400, {"message": f"could not register demo sources: {e}. "
                                             f"Run: uv run python ../bench/load_data.py --sf 0.01 --shop"}) from e
    return {"registered": names}


# ------------------------------------------------------------------ catalogue
@app.get("/api/catalog")
def catalog():
    return [table_dict(t) for t in engine.catalog.list_tables(include_disabled=True)]


def table_or_404(tid: int):
    for t in engine.catalog.list_tables(include_disabled=True):
        if t.id == tid:
            return t
    raise HTTPException(404, {"message": f"table {tid} not found"})


@app.get("/api/catalog/tables/{tid}")
def get_table(tid: int):
    return table_dict(table_or_404(tid))


@app.get("/api/catalog/tables/{tid}/preview")
def preview(tid: int, limit: int = 50):
    t = table_or_404(tid)
    s = engine.catalog.get_source(t.source_id)
    try:
        rows = engine.connector(s).preview(t, min(limit, 500))
    except ConnectorError as e:
        raise HTTPException(400, {"message": str(e)}) from e
    return {"columns": [c.name for c in t.visible_columns], "rows": rows_json(rows)}


@app.patch("/api/catalog/tables/{tid}")
def rename_table(tid: int, body: TablePatch):
    t = table_or_404(tid)
    name = body.name.strip().lower()
    if not name.replace("_", "").isalnum():
        raise HTTPException(400, {"message": "table names may use letters, digits and _ only"})
    if any(o.name == name and o.source_id == t.source_id for o in engine.catalog.list_tables(include_disabled=True)):
        raise HTTPException(400, {"message": f"this source already has a table named '{name}'"})
    engine.catalog.rename_table(tid, name)
    return get_table(tid)


@app.patch("/api/catalog/columns/{cid}")
def patch_column(cid: int, body: ColumnPatch):
    if body.name is not None and not body.name.replace("_", "").isalnum():
        raise HTTPException(400, {"message": "column names may use letters, digits and _ only"})
    try:
        engine.catalog.update_column(cid, body.name.lower() if body.name else None, body.type, body.hidden,
                                 body.description)
    except ValueError as e:
        raise HTTPException(400, {"message": str(e)}) from e
    return {"ok": True}


# ------------------------------------------------------------------ queries
def _oracle_check(sql: str, rows) -> dict:
    from fedq.oracle import compare, oracle_available, oracle_rows

    if not oracle_available():
        return {"status": "unavailable", "message": "no oracle database (load demo data first)"}
    try:
        expected = oracle_rows(sql)
    except Exception as e:  # noqa: BLE001 — query uses tables the oracle does not have
        return {"status": "unavailable", "message": f"oracle cannot run this query: {str(e).splitlines()[0]}"}
    ok, msg = compare(expected, rows, ordered="order by" in sql.lower())
    return {"status": "match" if ok else "mismatch", "message": msg, "expected_rows": len(expected)}


@app.post("/api/query")
def run_query(body: QueryIn):
    cancel = threading.Event()
    if body.client_id:
        RUNNING[body.client_id] = cancel
    try:
        r = engine.run(body.sql, body.strategy, run_options(body.options), cancel=cancel)
    except QueryError as e:
        raise query_error(e) from e
    finally:
        if body.client_id:
            RUNNING.pop(body.client_id, None)
    remember(r)
    out = result_payload(r)
    if body.check_oracle:
        out["oracle"] = _oracle_check(body.sql, r.rows)
    return out


@app.post("/api/query/cancel/{client_id}")
def cancel_query(client_id: str):
    ev = RUNNING.get(client_id)
    if ev:
        ev.set()
    return {"cancelled": bool(ev)}


@app.post("/api/compare")
def compare_strategies(body: CompareIn):
    runs = []
    for s in body.strategies:
        try:
            r = engine.run(body.sql, s, run_options(body.options))
        except QueryError as e:
            raise query_error(e) from e
        remember(r)
        runs.append(r)
    from fedq.oracle import compare as cmp_rows

    reference = runs[0].rows
    ordered = "order by" in body.sql.lower()
    out = {"runs": [], "oracle": _oracle_check(body.sql, reference) if body.check_oracle else None}
    for r in runs:
        same, msg = cmp_rows(reference, r.rows, ordered)
        p = result_payload(r, 0, 100)
        p["agrees_with_first"] = same
        p["agreement_message"] = msg
        out["runs"].append(p)
    return out


# ---------------------------------------------------------------- English -> SQL (local model)

class AskIn(BaseModel):
    question: str
    model: str | None = None


@app.get("/api/assistant/status")
def assistant_status():
    try:
        models = nl.models()
    except nl.AssistantError as e:
        return {"available": False, "error": str(e), "models": [], "default_model": nl.DEFAULT_MODEL,
                "url": nl.OLLAMA_URL}
    names = [m["name"] for m in models]
    default = nl.DEFAULT_MODEL if nl.DEFAULT_MODEL in names else (names[0] if names else None)
    return {"available": bool(models), "error": None if models else "no models pulled — run: ollama pull "
            + nl.DEFAULT_MODEL, "models": models, "default_model": default, "url": nl.OLLAMA_URL}


@app.post("/api/assistant/warm")
def assistant_warm(body: AskIn):
    try:
        nl.warm(body.model or nl.DEFAULT_MODEL)
    except nl.AssistantError as e:
        raise HTTPException(503, {"message": str(e)}) from e
    return {"ok": True}


@app.post("/api/assistant/sql")
def assistant_sql(body: AskIn):
    """Propose SQL for an English question. Never runs it: the user reviews and approves first."""
    try:
        return nl.Assistant(engine.catalog, model=body.model).suggest(body.question).to_dict()
    except nl.AssistantError as e:
        raise HTTPException(503, {"message": str(e)}) from e


@app.post("/api/explain")
def explain(body: QueryIn):
    try:
        return engine.explain(body.sql, body.strategy, run_options(body.options))
    except QueryError as e:
        raise query_error(e) from e


@app.get("/api/query/{qid}/rows")
def page(qid: str, offset: int = 0, limit: int = PAGE):
    r = RESULT_CACHE.get(qid)
    if r is None:
        raise HTTPException(404, {"message": "result expired; run the query again"})
    return {"rows": rows_json(r.rows[offset:offset + min(limit, 5000)]), "offset": offset, "row_count": len(r.rows)}


@app.get("/api/query/{qid}/export")
def export(qid: str, format: str = "csv"):
    r = RESULT_CACHE.get(qid)
    if r is None:
        raise HTTPException(404, {"message": "result expired; run the query again"})
    names = [c["name"] for c in r.columns]
    if format == "json":
        body = json.dumps([dict(zip(names, row)) for row in rows_json(r.rows)], indent=1)
        return Response(body, media_type="application/json",
                        headers={"Content-Disposition": f"attachment; filename=fedq-{qid}.json"})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(names)
    w.writerows(rows_json(r.rows))
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=fedq-{qid}.csv"})


# ------------------------------------------------------------------ history & saved
@app.get("/api/history")
def history(limit: int = 100):
    return engine.catalog.history(limit)


@app.get("/api/history/{qid}")
def history_item(qid: str):
    d = engine.catalog.get_logged_query(qid)
    if d is None:
        raise HTTPException(404, {"message": "not found"})
    return d


# ------------------------------------------------------------------ datasets
DATASET_JOB: dict = {"status": "idle"}


@app.get("/api/datasets")
def list_datasets():
    from fedq import datasets as dsets

    return {"active": dsets.active(), "available": dsets.available(), "switch": DATASET_JOB}


@app.post("/api/datasets/{ds}/activate")
def activate_dataset(ds: str):
    from fedq import datasets as dsets
    from fedq.demo import use_dataset

    if ds not in {d["id"] for d in dsets.available()}:
        raise HTTPException(404, {"message": f"dataset '{ds}' is not loaded"})
    if DATASET_JOB.get("status") == "running" or any(j.status == "running" for j in BENCH_JOBS.values()):
        raise HTTPException(409, {"message": "a dataset switch or benchmark is already running"})
    DATASET_JOB.clear()
    DATASET_JOB.update({"status": "running", "dataset": ds, "log": [], "started_at": time.time()})

    def work():
        try:
            r = use_dataset(engine, ds, log=lambda m: DATASET_JOB["log"].append(m.strip()))
            RESULT_CACHE.clear()
            DATASET_JOB.update({"status": "done", "seconds": r["seconds"]})
        except Exception as e:  # noqa: BLE001
            DATASET_JOB.update({"status": "error", "error": str(e)})

    threading.Thread(target=work, daemon=True, name=f"dataset-{ds}").start()
    return DATASET_JOB


# ------------------------------------------------------------------ benchmark lab
BENCH_JOBS: OrderedDict[str, bench.BenchmarkRun] = OrderedDict()


class BenchIn(BaseModel):
    queries: list[str] | None = None
    variants: list[str] = Field(default_factory=lambda: list(bench.DEFAULT_VARIANTS))
    profile: str = "lan"
    repetitions: int = Field(3, ge=1, le=20)
    warmup: int = Field(1, ge=0, le=5)


@app.get("/api/bench/options")
def bench_options():
    return {
        "queries": [{"id": q, "title": bench.describe(s)} for q, s in bench.load_workload().items()],
        "variants": [{"id": v.id, "label": v.label, "default": v.id in bench.DEFAULT_VARIANTS}
                     for v in bench.VARIANTS.values()],
        "profiles": {k: v["label"] for k, v in NETWORK_PROFILES.items()},
    }


@app.post("/api/bench/run")
def bench_run(body: BenchIn):
    if any(j.status == "running" for j in BENCH_JOBS.values()) or DATASET_JOB.get("status") == "running":
        raise HTTPException(409, {"message": "a benchmark or dataset switch is already running"})
    try:
        job = bench.BenchmarkRun(engine, bench.BenchConfig(body.queries, body.variants, body.profile,
                                                           body.repetitions, body.warmup))
    except ValueError as e:
        raise HTTPException(400, {"message": str(e)}) from e

    def work():
        job.run()
        if job.cells:
            job.save()

    BENCH_JOBS[job.id] = job
    while len(BENCH_JOBS) > 10:
        BENCH_JOBS.popitem(last=False)
    threading.Thread(target=work, daemon=True, name=f"bench-{job.id}").start()
    return job.progress()


@app.get("/api/bench/jobs/{jid}")
def bench_job(jid: str):
    job = BENCH_JOBS.get(jid)
    if job is None:
        raise HTTPException(404, {"message": "no such benchmark job"})
    return {**job.progress(), "result": job.result()}


@app.post("/api/bench/jobs/{jid}/cancel")
def bench_cancel(jid: str):
    job = BENCH_JOBS.get(jid)
    if job is None:
        raise HTTPException(404, {"message": "no such benchmark job"})
    job.cancel.set()
    return job.progress()


@app.get("/api/bench/results")
def bench_results():
    return bench.list_results()


@app.get("/api/bench/results/{rid}")
def bench_result(rid: str):
    r = bench.load_result(rid)
    if r is None:
        raise HTTPException(404, {"message": "no such benchmark result"})
    return r


@app.get("/api/saved-queries")
def saved_queries():
    saved = engine.catalog.saved_queries()
    if not saved and WORKLOAD.exists():  # seed with the benchmark workload
        for f in sorted(WORKLOAD.glob("*.sql")):
            text = f.read_text()
            title = text.splitlines()[0].lstrip("- ").strip() if text.startswith("--") else f.stem
            engine.catalog.save_query(title, text, "workload")
        saved = engine.catalog.saved_queries()
    return saved


@app.post("/api/saved-queries")
def save_query(body: SavedQueryIn):
    return {"id": engine.catalog.save_query(body.name, body.sql, body.tags)}


@app.delete("/api/saved-queries/{qid}")
def delete_saved(qid: int):
    engine.catalog.delete_saved_query(qid)
    return {"ok": True}


@app.exception_handler(ConnectorError)
def connector_error(_, exc: ConnectorError):
    return JSONResponse(status_code=502, content={"detail": {"message": str(exc), "kind": "source"}})



