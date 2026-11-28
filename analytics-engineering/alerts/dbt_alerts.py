#!/usr/bin/env python
"""Run `dbt source freshness` and `dbt test`, and post a failure to a Slack incoming webhook.

    SLACK_WEBHOOK_URL=http://127.0.0.1:9099/services/T000/B000/XXXX python analytics-engineering/alerts/dbt_alerts.py
    python analytics-engineering/alerts/dbt_alerts.py --target mut --vars "{raw_schema: raw_alert}"     # what the tests use

Exit codes: 0 everything passed (nothing is posted, unless --notify-success); 1 something failed and the alert was delivered; 2 something failed and the alert could NOT be
delivered (the failures are printed, so a scheduler that ignores stdout still sees a failing exit code). The webhook address is read from the environment and never printed:
a Slack webhook address is a secret.
A freshness result of warn or error and a test result of fail, warn or error are all reported; a source that has never loaded counts as stale.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DBT_DIR = HERE.parent / "dbt"
DBT = DBT_DIR / ".venv" / ("Scripts/dbt.exe" if os.name == "nt" else "bin/dbt")

BAD_FRESHNESS = ("warn", "error", "runtime error")
BAD_TEST = ("fail", "warn", "error")


def human_age(seconds) -> str:
    if seconds is None:
        return "never loaded"
    s = int(seconds)
    if s >= 86400:
        return f"{s // 86400} days {(s % 86400) // 3600} hours"
    return f"{s // 3600} hours {(s % 3600) // 60} minutes"


def parse_freshness(sources_json: dict) -> list[dict]:
    """Stale sources from target/sources.json."""
    out = []
    for r in sources_json.get("results", []):
        status = r.get("status")
        if status in BAD_FRESHNESS:
            crit = r.get("criteria") or {}
            limit = crit.get("error_after") if status != "warn" else crit.get("warn_after")
            out.append({"kind": "freshness", "name": r["unique_id"].split(".", 2)[2], "status": status, "age": human_age(r.get("max_loaded_at_time_ago_in_s")),
                        "limit": f"{limit['count']} {limit['period']}" if limit and limit.get("count") else "?", "last_loaded": r.get("max_loaded_at")})
    return out


def parse_tests(run_results: dict) -> list[dict]:
    """Failed tests from target/run_results.json, with how many rows they returned."""
    out = []
    for r in run_results.get("results", []):
        if r["unique_id"].startswith("test.") and r.get("status") in BAD_TEST:
            out.append({"kind": "test", "name": r["unique_id"].split(".")[2], "status": r["status"], "rows": r.get("failures"), "message": (r.get("message") or "")[:200]})
    return out


def build_message(problems: list[dict], where: str) -> dict:
    """A Slack message: a title with the date, a section per kind with one short line per problem, and a pointer to the full record."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    stale = [p for p in problems if p["kind"] == "freshness"]
    failed = [p for p in problems if p["kind"] == "test"]
    lines = [f"*dbt checks failed, {stamp}*", f"Where: {where}"]
    if stale:
        lines += ["", f"*Stale sources ({len(stale)})*"]
        lines += [f"- `{p['name']}`: {p['status']}, last loaded {p['age']} ago (limit {p['limit']})" for p in stale]
    if failed:
        lines += ["", f"*Failing tests ({len(failed)})*"]
        lines += [f"- `{p['name']}`: {p['status']}" + (f", {p['rows']} row(s) returned" if p.get("rows") is not None else "") for p in failed]
    lines += ["", "Full record: analytics-engineering/dbt/target/run_results.json and sources.json on the machine that ran this."]
    return {"text": "\n".join(lines)}


def post(url: str, message: dict, timeout: float = 10) -> None:
    req = urllib.request.Request(url, data=json.dumps(message).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
        if r.status != 200 or body.strip() != "ok":
            raise RuntimeError(f"webhook answered {r.status} {body[:80]}")


def run_dbt(args: list[str], extra: list[str]) -> subprocess.CompletedProcess:
    cmd = [str(DBT), *args, "--profiles-dir", str(DBT_DIR), "--project-dir", str(DBT_DIR), *extra]
    return subprocess.run(cmd, cwd=DBT_DIR, capture_output=True, text=True, env=dict(os.environ, DBT_USE_COLORS="0"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", help="dbt target (default: the profile's own)")
    ap.add_argument("--vars", help="dbt --vars string")
    ap.add_argument("--notify-success", action="store_true", help="post a short all-clear too")
    ap.add_argument("--webhook-env", default="SLACK_WEBHOOK_URL")
    args = ap.parse_args()
    extra = (["--target", args.target] if args.target else []) + (["--vars", args.vars] if args.vars else [])
    where = f"target {args.target or 'default'}" + (f", vars {args.vars}" if args.vars else "")

    problems: list[dict] = []
    fresh = run_dbt(["source", "freshness"], extra)
    src = DBT_DIR / "target" / "sources.json"
    if src.exists() and fresh.returncode in (0, 1):
        problems += parse_freshness(json.loads(src.read_text(encoding="utf-8")))
    elif fresh.returncode != 0:
        problems.append({"kind": "freshness", "name": "dbt source freshness did not run", "status": "error", "age": "unknown", "limit": "?", "last_loaded": None})
    tests = run_dbt(["test"], extra)
    rr = DBT_DIR / "target" / "run_results.json"
    if rr.exists() and tests.returncode in (0, 1):
        problems += parse_tests(json.loads(rr.read_text(encoding="utf-8")))
    elif tests.returncode != 0:
        problems.append({"kind": "test", "name": "dbt test did not run", "status": "error", "rows": None, "message": (tests.stdout + tests.stderr)[-200:]})

    if not problems:
        print("dbt source freshness and dbt test: all passed")
        if args.notify_success and os.environ.get(args.webhook_env):
            try:
                post(os.environ[args.webhook_env], {"text": f"dbt checks passed, {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC} ({where})"})
            except Exception as exc:  # noqa: BLE001
                print(f"all-clear not delivered: {type(exc).__name__}", file=sys.stderr)
        return 0

    message = build_message(problems, where)
    print(message["text"])
    url = os.environ.get(args.webhook_env)
    if not url:
        print(f"ALERT NOT DELIVERED: {args.webhook_env} is not set", file=sys.stderr)
        return 2
    try:
        post(url, message)
    except (urllib.error.URLError, OSError, RuntimeError, ValueError) as exc:
        print(f"ALERT NOT DELIVERED: {type(exc).__name__}: {str(exc)[:120]}", file=sys.stderr)
        return 2
    print("alert delivered", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
