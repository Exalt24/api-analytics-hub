#!/usr/bin/env python
"""NLQ check: a local model must answer business questions by writing a CUBE QUERY (not SQL); the harness runs the query on Cube and compares the number
with a hand written expected value computed by plain SQL on the raw tables (questions.py).

    python analytics-engineering/nlq/harness.py run --model qwen3:14b --trials 3 --temperature 0.4 --slice 1/3 --out analytics-engineering/nlq/results/qwen3-14b.jsonl
    python analytics-engineering/nlq/harness.py run --oracle --trials 1 --out /tmp/oracle.jsonl    # a perfect model: must score 100%, proves the key and the comparison
    python analytics-engineering/nlq/harness.py report analytics-engineering/nlq/results/qwen3-14b.jsonl   # accuracy, intervals, every failed trial

Needs the warehouse on 5441 and Cube on 4000 (analytics-engineering/cube/compose.yaml) and, for a model run, Ollama on 11434.
A trial is correct only if the query runs and its number (or its groups, or its winner) equals the expected value. A query that Cube rejects, output that is not a
usable query and a number that is wrong are three different failures and are counted apart.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from questions import QUESTIONS  # noqa: E402

CUBE = os.environ.get("AE_CUBE_URL", "http://127.0.0.1:4000")
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
SECRET = os.environ.get("CUBEJS_API_SECRET", "ae-local-throwaway-secret")

# ---------------------------------------------------------------------------- Cube

def _token() -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps({"iat": int(time.time()), "exp": int(time.time()) + 3600}).encode())
    return f"{head}.{body}.{b64(hmac.new(SECRET.encode(), f'{head}.{body}'.encode(), hashlib.sha256).digest())}"


def cube_get(path: str, query: dict | None = None) -> dict:
    url = f"{CUBE}/cubejs-api/v1/{path}" + ("?query=" + urllib.request.quote(json.dumps(query)) if query is not None else "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": _token()}), timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


def run_cube(query: dict) -> dict:
    """The Cube answer, or {"error": ...}; waits while Cube says 'Continue wait'."""
    for _ in range(120):
        out = cube_get("load", query)
        if out.get("error") == "Continue wait":
            time.sleep(1)
            continue
        return out
    return {"error": "Cube kept saying Continue wait"}


def cube_members() -> dict:
    """Every measure and dimension with its type and description, for the prompt."""
    meta = cube_get("meta")
    out = {"measures": [], "dimensions": []}
    for c in meta["cubes"]:
        for kind in ("measures", "dimensions"):
            for m in c[kind]:
                out[kind].append((m["name"], m.get("type", ""), m.get("description") or m.get("shortTitle", "")))
    return out


# ---------------------------------------------------------------------------- the model

QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "measures": {"type": "array", "items": {"type": "string"}},
        "dimensions": {"type": "array", "items": {"type": "string"}},
        "timeDimensions": {"type": "array", "items": {"type": "object", "properties": {
            "dimension": {"type": "string"},
            "granularity": {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]},
            "dateRange": {"type": "array", "items": {"type": "string"}}}, "required": ["dimension"]}},
        "filters": {"type": "array", "items": {"type": "object", "properties": {
            "member": {"type": "string"},
            "operator": {"type": "string", "enum": ["equals", "notEquals", "gt", "gte", "lt", "lte"]},
            "values": {"type": "array", "items": {"type": "string"}}}, "required": ["member", "operator", "values"]}},
        "order": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "limit": {"type": "integer"},
    },
    "required": ["measures"],
}


def system_prompt(members: dict) -> str:
    lines = ["You turn a business question into ONE Cube query. Reply with the query as JSON and nothing else. Do not write SQL.",
             "Use only the measures and dimensions listed below, spelled exactly. The data covers 1 May 2026 to 31 October 2026.",
             "A time range is timeDimensions: [{\"dimension\": <time dimension>, \"dateRange\": [\"YYYY-MM-DD\", \"YYYY-MM-DD\"]}], both ends included; add \"granularity\" only to split by day, week, month, quarter or year.",
             "A filter is {\"member\": ..., \"operator\": equals|notEquals|gt|gte|lt|lte, \"values\": [\"...\"]}; booleans are written \"true\" and \"false\".",
             "order is a list of [member, \"asc\" or \"desc\"]. Use limit for 'which one' questions.", "", "MEASURES (name, type: description):"]
    lines += [f"- {n} ({t}): {d}" for n, t, d in members["measures"]]
    lines += ["", "DIMENSIONS (name, type: description):"] + [f"- {n} ({t}): {d}" for n, t, d in members["dimensions"]]
    return "\n".join(lines)


def ask_ollama(model: str, system: str, question: str, temperature: float, seed: int) -> tuple[str, float]:
    body = {"model": model, "stream": False, "think": False, "format": QUERY_SCHEMA, "keep_alive": "20m",
            "options": {"temperature": temperature, "seed": seed, "num_ctx": 8192, "num_predict": 600},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": question}]}
    t0 = time.time()
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.loads(r.read())
    return out["message"]["content"], time.time() - t0


# ---------------------------------------------------------------------------- expected values and comparison

def expected_rows(sql: str) -> list[tuple]:
    import psycopg2

    conn = psycopg2.connect(PG)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()
    finally:
        conn.close()


MONTHS = {m: f"2026-{i:02d}" for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], 1)}


def norm_key(v) -> str:
    """A group label in one form: a date as its month YYYY-MM, and a bare month name as that month of 2026 (the data covers one year, so the name is unambiguous)."""
    s = str(v)
    if re.match(r"^\d{4}-\d{2}-\d{2}T", s):
        return s[:7]
    return MONTHS.get(s, s)


def key_columns(row: dict, measure: str) -> list[str]:
    """The group-by values of a Cube row. A time dimension with a granularity comes back twice ("orders.order_date.month" and "orders.order_date"); keep the granular one."""
    cols = [k for k in row if k != measure]
    return [k for k in cols if not any(o.startswith(k + ".") for o in cols)]


def close(a, b) -> bool:
    a, b = float(a), float(b)
    return math.isclose(a, b, rel_tol=1e-6, abs_tol=0.005 if abs(b) >= 10 else 1e-5)


def compare(question: dict, rows: list[tuple], answer: dict) -> tuple[str, object, object]:
    """Return (status, got, expected): status is correct, wrong_value or wrong_shape."""
    data = answer.get("data", [])
    measure = (answer.get("query", {}).get("measures") or [None])[0]
    if not data or measure is None:
        return "wrong_shape", "no rows", rows
    shape = question["shape"]

    def value(row):
        v = row.get(measure)
        return None if v is None else Decimal(str(v))

    if shape == "scalar":
        want = rows[0][0]
        if len(data) != 1:
            return "wrong_shape", f"{len(data)} rows", float(want)
        got = value(data[0])
        return ("correct" if got is not None and close(got, want) else "wrong_value"), (None if got is None else float(got)), float(want)
    if shape == "top1":
        want = rows[0][0]
        got = [norm_key(data[0][c]) for c in key_columns(data[0], measure)]
        # an extra identifier column beside the asked label is fine; the winner must be one of the first row's labels
        return ("correct" if want in got else "wrong_value"), (got[0] if got else None), want
    want = {str(r[0]): float(r[1]) for r in rows}
    cols = key_columns(data[0], measure)
    if not cols or any(value(row) is None for row in data):
        return "wrong_shape", "rows have no group label or no number", want
    # every key column is tried: an identifier column next to the label (campaign_id beside campaign_name) does not change the answer
    best = None
    for c in cols:
        got: dict[str, float] = {}
        for row in data:
            got[norm_key(row[c])] = got.get(norm_key(row[c]), 0.0) + float(value(row))
        if set(got) == set(want):
            if all(close(got[k], want[k]) for k in want):
                return "correct", got, want
            best = best or got
    if best is not None:
        return "wrong_value", best, want
    return "wrong_shape", {"groups": sorted({norm_key(row[cols[0]]) for row in data})}, {"groups": sorted(want)}


def diagnose(question: dict, query: dict | None, status: str) -> str:
    """What differs from the perfect query, in a sentence; empty for a correct trial."""
    if status == "correct":
        return ""
    if query is None:
        return "no usable query"
    oracle = question["oracle"]
    parts = []
    if (query.get("measures") or []) != oracle["measures"]:
        parts.append(f"measure {query.get('measures')} instead of {oracle['measures']}")
    if sorted(query.get("dimensions") or []) != sorted(oracle.get("dimensions") or []):
        parts.append(f"dimensions {query.get('dimensions') or []} instead of {oracle.get('dimensions') or []}")
    if json.dumps(query.get("timeDimensions") or [], sort_keys=True) != json.dumps(oracle.get("timeDimensions") or [], sort_keys=True):
        parts.append(f"time {query.get('timeDimensions') or []} instead of {oracle.get('timeDimensions') or []}")
    if json.dumps(query.get("filters") or [], sort_keys=True) != json.dumps(oracle.get("filters") or [], sort_keys=True):
        parts.append(f"filters {query.get('filters') or []} instead of {oracle.get('filters') or []}")
    if question["shape"] == "top1" and (not query.get("order") or query.get("limit") != 1):
        parts.append("no order and limit 1")
    return "; ".join(parts) or "same query shape, different number"


def run_trial(question: dict, raw: str | None, seconds: float = 0.0, oracle: bool = False) -> dict:
    rec = {"id": question["id"], "question": question["question"], "seconds": round(seconds, 2), "raw": raw}
    query = question["oracle"] if oracle else None
    if not oracle:
        try:
            query = json.loads(raw)
            if not isinstance(query, dict) or not query.get("measures"):
                raise ValueError("no measures")
        except (ValueError, TypeError):
            rec.update(status="bad_output", query=None, got=None, expected=None, diagnosis="output is not a usable Cube query")
            return rec
        query = {k: v for k, v in query.items() if v not in (None, [], "")}
    rec["query"] = query
    answer = run_cube(query)
    if "error" in answer:
        rec.update(status="cube_error", got=str(answer["error"])[:200], expected=None, diagnosis=diagnose(question, query, "cube_error"))
        return rec
    rows = expected_rows(question["sql"])
    status, got, want = compare(question, rows, answer)
    rec.update(status=status, got=got, expected=want, diagnosis=diagnose(question, query, status))
    return rec


# ---------------------------------------------------------------------------- statistics

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def cluster_bootstrap(per_question: dict[str, list[bool]], iters: int = 10000, seed: int = 7) -> tuple[float, float]:
    """95% interval for the mean accuracy when whole questions are resampled: the trials of one question are not independent, so this is the honest width."""
    rng = random.Random(seed)
    ids = list(per_question)
    means = []
    for _ in range(iters):
        sample = [rng.choice(ids) for _ in ids]
        k = sum(sum(per_question[i]) for i in sample)
        n = sum(len(per_question[i]) for i in sample)
        means.append(k / n)
    means.sort()
    return means[int(0.025 * iters)], means[int(0.975 * iters) - 1]


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    k = sum(r["status"] == "correct" for r in rows)
    per_q: dict[str, list[bool]] = {}
    for r in rows:
        per_q.setdefault(r["id"], []).append(r["status"] == "correct")
    lo, hi = wilson(k, n)
    blo, bhi = cluster_bootstrap(per_q) if per_q else (0.0, 1.0)
    kinds = {}
    for r in rows:
        kinds[r["status"]] = kinds.get(r["status"], 0) + 1
    return {"trials": n, "correct": k, "accuracy": k / n if n else 0.0, "wilson": (lo, hi), "bootstrap": (blo, bhi), "questions": len(per_q), "by_status": kinds, "per_question": per_q}


# ---------------------------------------------------------------------------- report

def build_report(rows: list[dict], title: str = "NLQ check") -> str:
    s = summarise(rows)
    notes = {q["id"]: q["note"] for q in QUESTIONS}
    models = sorted({r.get("model", "?") for r in rows})
    out = [f"# {title}", "",
           f"Model: {', '.join(models)}. {s['questions']} questions, {s['trials']} trials. The model answers with a Cube query; the number is compared with SQL written by hand on the raw tables.", "",
           f"**Accuracy: {s['correct']} of {s['trials']} trials = {s['accuracy']:.1%}.**", "",
           f"- 95% Wilson interval, trials treated as independent: {s['wilson'][0]:.1%} to {s['wilson'][1]:.1%}",
           f"- 95% interval resampling whole questions (10,000 draws, seed 7): {s['bootstrap'][0]:.1%} to {s['bootstrap'][1]:.1%}. This is the one to trust, since the trials of one question are not independent.",
           f"- Trials by outcome: " + ", ".join(f"{k} {v}" for k, v in sorted(s['by_status'].items())), "",
           "## Per question", "", "| Question id | Correct | Trials | Question |", "|---|---|---|---|"]
    text = {r["id"]: r["question"] for r in rows}
    for qid, res in s["per_question"].items():
        out.append(f"| {qid} | {sum(res)} | {len(res)} | {text[qid]} |")
    fails = [r for r in rows if r["status"] != "correct"]
    out += ["", f"## Failed trials ({len(fails)}), all kept", ""]
    for r in fails:
        out += [f"### {r['id']} (trial {r.get('trial', '?')}): {r['status']}", "", f"Question: {r['question']}", "",
                f"Query the model wrote: `{json.dumps(r.get('query'), sort_keys=True)}`", "",
                f"Got: `{json.dumps(r.get('got'), default=str)[:300]}`; expected: `{json.dumps(r.get('expected'), default=str)[:300]}`", "",
                f"What differs: {r.get('diagnosis')}", ""]
        if notes.get(r["id"]):
            out += [f"Note written with the question before the run (what the question was meant to probe, not a finding): {notes[r['id']]}", ""]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------- command line

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", default="qwen3:14b")
    r.add_argument("--trials", type=int, default=3)
    r.add_argument("--temperature", type=float, default=0.4)
    r.add_argument("--oracle", action="store_true")
    r.add_argument("--slice", help="e.g. 1/3: only that share of the questions, so a long run fits the foreground limit")
    r.add_argument("--only", help="comma separated question ids")
    r.add_argument("--out", required=True)
    g = sub.add_parser("regrade", help="grade the stored outputs of an earlier run again with the current questions and comparison, without asking the model anything")
    g.add_argument("results")
    g.add_argument("--out", required=True)
    p = sub.add_parser("report")
    p.add_argument("results")
    p.add_argument("--md", help="write the report here instead of printing it")
    args = ap.parse_args()

    if args.cmd == "regrade":
        byid = {q["id"]: q for q in QUESTIONS}
        kept = changed = dropped = 0
        with Path(args.out).open("w", encoding="utf-8") as f:
            for ln in Path(args.results).read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                old = json.loads(ln)
                if old["id"] not in byid:
                    dropped += 1
                    continue
                new = run_trial(byid[old["id"]], old["raw"], old.get("seconds", 0.0))
                new.update(trial=old.get("trial"), model=old.get("model"), temperature=old.get("temperature"), first_status=old["status"])
                changed += new["status"] != old["status"]
                kept += 1
                f.write(json.dumps(new, default=str) + chr(10))
        print(f"{kept} trials graded again, {changed} changed status, {dropped} dropped because their question is no longer in the set")
        return 0

    if args.cmd == "report":
        rows = [json.loads(ln) for ln in Path(args.results).read_text(encoding="utf-8").splitlines() if ln.strip()]
        text = build_report(rows)
        Path(args.md).write_text(text, encoding="utf-8") if args.md else print(text)
        return 0

    qs = QUESTIONS
    if args.only:
        qs = [q for q in qs if q["id"] in args.only.split(",")]
    if args.slice:
        i, n = (int(x) for x in args.slice.split("/"))
        qs = qs[(i - 1) * len(qs) // n: i * len(qs) // n]
    system = None if args.oracle else system_prompt(cube_members())
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    correct = total = 0
    with out.open("a", encoding="utf-8") as f:
        for q in qs:
            for trial in range(args.trials):
                if args.oracle:
                    rec = run_trial(q, None, 0.0, oracle=True)
                else:
                    raw, secs = ask_ollama(args.model, system, q["question"], args.temperature, seed=1000 + trial)
                    rec = run_trial(q, raw, secs)
                rec.update(trial=trial + 1, model="oracle" if args.oracle else args.model, temperature=args.temperature)
                f.write(json.dumps(rec, default=str) + "\n")
                f.flush()
                total += 1
                correct += rec["status"] == "correct"
                print(f"{rec['status']:12s} {q['id']} trial {trial + 1} ({rec['seconds']}s)", flush=True)
    print(f"{correct} of {total} trials correct")
    return 0 if (not args.oracle or correct == total) else 1


if __name__ == "__main__":
    sys.exit(main())
