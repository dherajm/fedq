"""English -> SQL with a small local model (Ollama). Nothing leaves the machine.

Flow:  question -> prompt (live catalogue: tables, columns, types, join keys, common values,
date ranges) -> model -> SQL -> FedQ's own binder checks it -> if it fails, one repair
round with the error message -> SQL returned to the user, who reviews it before running.

The model never runs anything; it only proposes text. FedQ only executes SELECT, and the
user approves every generated query.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field

from fedq.catalog.store import Catalog, TableInfo
from fedq.sql.binder import Binder, QueryError

OLLAMA_URL = os.environ.get("FEDQ_OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_MODEL = os.environ.get("FEDQ_NL_MODEL", "qwen2.5-coder:3b")
KIND_LABEL = {"postgres": "PostgreSQL", "mongodb": "MongoDB", "csv": "CSV", "xml": "XML"}
MAX_LISTED_VALUES = 25

RULES = """You write one SQL SELECT statement that answers the user's question over the tables below.
The tables live in different databases, but you query them as if they were one PostgreSQL database.

Rules:
- Use only the tables and columns listed. Never invent columns.
- Use as few tables as possible: join a table only if the question needs one of its columns.
- Join tables with the join keys listed. Use short table aliases.
- Write text values exactly as listed under "values" (they are case-sensitive).
- Dates: DATE '2024-01-01'; ranges as d >= DATE '...' AND d < DATE '...'; EXTRACT(YEAR FROM d) / MONTH / DAY.
- Allowed: JOIN ... ON (inner joins only), WHERE, GROUP BY, HAVING, ORDER BY, LIMIT, DISTINCT, CASE,
  COUNT/SUM/AVG/MIN/MAX, COUNT(DISTINCT x), ROUND(x, n), LIKE, IN (list of values), BETWEEN.
- Not allowed: subqueries, WITH, UNION, LEFT/RIGHT/FULL joins, window functions, || string concatenation.
- "Top N" or "most/highest" means ORDER BY ... DESC LIMIT N. Give readable column aliases.
- Reply with the SQL only, no explanation, no markdown."""


@dataclass
class Suggestion:
    sql: str
    valid: bool
    error: str | None
    model: str
    attempts: int
    ms: float
    model_ms: list[float] = field(default_factory=list)
    prompt_tokens: int = 0
    output_tokens: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


class AssistantError(Exception):
    pass


# ---------------------------------------------------------------- schema context

def _singular(name: str) -> str:
    if name.endswith("ies"):
        return name[:-3] + "y"
    if name.endswith("s") and not name.endswith("ss"):
        return name[:-1]
    return name


def join_keys(tables: list[TableInfo]) -> list[str]:
    """Guess foreign keys from column names: orders.customer_id -> customers.customer_id.
    A column <x>_id points at the table whose singular name is <x> and that has that column."""
    owner = {}
    for t in tables:
        for c in t.visible_columns:
            if c.name == f"{_singular(t.name)}_id":
                owner[c.name] = t.name
    out = []
    for t in tables:
        for c in t.visible_columns:
            if c.name.endswith("_id") and c.name in owner and owner[c.name] != t.name:
                out.append(f"{t.name}.{c.name} = {owner[c.name]}.{c.name}")
    return out


def _fmt_value(v) -> str:
    return "'" + str(v).replace("'", "''") + "'" if isinstance(v, str) else str(v)


def schema_context(tables: list[TableInfo]) -> str:
    lines = []
    for t in tables:
        rows = f"{t.row_count:,} rows" if t.row_count is not None else "rows unknown"
        lines.append(f"TABLE {t.name}  -- {KIND_LABEL.get(t.source_kind, t.source_kind)} source "
                     f"{t.source_name}, {rows}")
        for c in t.visible_columns:
            note = ""
            st = c.stats or {}
            mcv = st.get("mcv")
            if c.type.value == "text" and mcv and st.get("ndv") and st["ndv"] <= MAX_LISTED_VALUES:
                note = "  values: " + ", ".join(_fmt_value(v) for v, _ in mcv)
            elif c.type.temporal and st.get("min"):
                note = f"  from {st['min'][:10]} to {st['max'][:10]}"
            elif c.type.value == "text" and mcv:
                note = "  e.g. " + ", ".join(_fmt_value(v) for v, _ in mcv[:5])
            if c.description:
                note += f"  -- {c.description}"
            lines.append(f"  {c.name} {c.type.value}{note}")
    keys = join_keys(tables)
    if keys:
        lines.append("JOIN KEYS")
        lines += [f"  {k}" for k in keys]
    return "\n".join(lines)


def value_matches(question: str, tables: list[TableInfo]) -> list[str]:
    """Value linking: words of the question that are stored values of a text column
    (from ANALYZE's value lists), e.g. 'Bengaluru' -> customers.city."""
    words = [w.strip(".'-") for w in re.findall(r"[\w&'.-]+", question.lower())]
    grams = {" ".join(words[i:i + n]) for n in (1, 2, 3) for i in range(len(words) - n + 1)}
    found: dict[str, list[str]] = {}
    for t in tables:
        for c in t.visible_columns:
            mcv = (c.stats or {}).get("mcv")
            if c.type.value != "text" or not mcv:
                continue
            for v, _ in mcv:
                if isinstance(v, str) and v.lower() in grams:
                    found.setdefault(v, []).append(f"{t.name}.{c.name}")
    return [f"{_fmt_value(v)} is a value of {' and '.join(cols)}" for v, cols in found.items()]


# ---------------------------------------------------------------- model call

def _post(path: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AssistantError(f"Ollama: {e.read().decode(errors='replace')[:300]}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise AssistantError(
            f"cannot reach the local model server at {OLLAMA_URL} — is Ollama running? ({e})") from e


def models() -> list[dict]:
    data = _post_get("/api/tags")
    return [{"name": m["name"], "size_gb": round(m["size"] / 1e9, 1),
             "params": m.get("details", {}).get("parameter_size")} for m in data.get("models", [])]


def _post_get(path: str) -> dict:
    try:
        with urllib.request.urlopen(OLLAMA_URL + path, timeout=3) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, TimeoutError) as e:
        raise AssistantError(f"cannot reach the local model server at {OLLAMA_URL} — is Ollama running?") from e


def warm(model: str) -> None:
    """Load the model into memory so the first question is fast."""
    _post("/api/generate", {"model": model, "prompt": "", "keep_alive": "30m"}, timeout=120)


def clean_sql(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        text = m.group(1)
    m = re.search(r"\b(SELECT|WITH)\b", text, flags=re.IGNORECASE)
    if not m:
        return ""
    text = text[m.start():]
    text = text.split(";")[0].strip()
    return text + ";" if text else ""


class Assistant:
    def __init__(self, catalog: Catalog, model: str | None = None, timeout_s: float = 60):
        self.catalog = catalog
        self.model = model or DEFAULT_MODEL
        self.timeout_s = timeout_s

    def _messages(self, question: str, tables: list[TableInfo]) -> list[dict]:
        system = (f"{RULES}\n\nToday is {dt.date.today().isoformat()}.\n\n{schema_context(tables)}")
        hints = value_matches(question, tables)
        user = question.strip()
        if hints:
            user += "\n\n(Hint: " + "; ".join(hints) + ".)"
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _chat(self, messages: list[dict]) -> dict:
        body = {"model": self.model, "messages": messages, "stream": False, "keep_alive": "30m",
                "think": False,
                "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 512}}
        try:
            return _post("/api/chat", body, self.timeout_s)
        except AssistantError as e:
            if "does not support thinking" in str(e):
                body.pop("think")
                return _post("/api/chat", body, self.timeout_s)
            raise

    def check(self, sql: str) -> str | None:
        try:
            Binder(self.catalog).bind(sql)
            return None
        except QueryError as e:
            return e.message
        except Exception as e:  # noqa: BLE001 - parser errors etc.
            return str(e)

    def suggest(self, question: str, max_attempts: int = 2) -> Suggestion:
        if not question.strip():
            raise AssistantError("ask a question first")
        t0 = time.perf_counter()
        tables = self.catalog.list_tables()
        if not tables:
            raise AssistantError("no enabled sources — register or enable a source first")
        messages = self._messages(question, tables)
        sql, error, model_ms, p_tok, o_tok = "", None, [], 0, 0
        for attempt in range(1, max_attempts + 1):
            t1 = time.perf_counter()
            resp = self._chat(messages)
            model_ms.append(round((time.perf_counter() - t1) * 1000, 1))
            p_tok += resp.get("prompt_eval_count", 0)
            o_tok += resp.get("eval_count", 0)
            raw = resp.get("message", {}).get("content", "")
            sql = clean_sql(raw)
            error = self.check(sql) if sql else "the model did not return a SELECT statement"
            if error is None:
                break
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"That query is not valid for this engine: {error}\n"
                                            "Fix it and reply with the corrected SQL only."},
            ]
        return Suggestion(sql=sql, valid=error is None, error=error, model=self.model, attempts=attempt,
                          ms=round((time.perf_counter() - t0) * 1000, 1), model_ms=model_ms,
                          prompt_tokens=p_tok, output_tokens=o_tok)
