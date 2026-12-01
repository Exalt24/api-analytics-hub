# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Prove an Asana Rule fires on a ticket the failure to ticket flow files, against a REAL Asana workspace. Writes a plain record of what each step saw.

    ASANA_TOKEN=... python scripts/asana_rule_check.py --project <gid> --out docs/test-runs/<date>-asana-rule.txt

The Rule is built by hand in Asana's Customize panel (Asana has no create endpoint for Rules): trigger "Task is added to this project", action "Change Priority to High". This script files a
brand new failure (so a new task is created), then reads the task back every second until its Priority custom field is High or the wait runs out, and reads the task's activity (its stories) for
the line Asana writes when a rule changes a field. It then sets the Priority to Low through the API and files the same failure again: that adds a comment, creates no task, and must not fire the
Rule again, because no task was added. The token is read from the environment and never printed.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.failure_ticket import AsanaSink, FailureReport, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402

LOG = "2026-12-01T16:00:01Z collected 9 items\n2026-12-01T16:00:02Z FAILED tests/test_gate.py::test_baseline - AssertionError: 2210 ms is past the limit 1625\nError: Process completed with exit code 1."
HOLD_SECONDS = 20


def priority_of(client: AsanaClient, gid: str) -> str | None:
    task = client.get_task(gid, "name,completed,custom_fields.name,custom_fields.enum_value.name")
    for field in task.get("custom_fields") or []:
        if field.get("name") == "Priority":
            return (field.get("enum_value") or {}).get("name")
    return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--project", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--db", default="asana-rule.db")
    p.add_argument("--wait", type=float, default=60.0)
    args = p.parse_args(argv)
    token = os.environ.get("ASANA_TOKEN", "")
    if not token:
        print("ASANA_TOKEN is not set", file=sys.stderr)
        return 1
    lines: list[str] = []

    def say(text: str) -> None:
        lines.append(text)
        print(text, flush=True)

    client = AsanaClient(token)
    flow = FailureTicketFlow(Ledger(args.db), AsanaSink(client, args.project), comment_gap=0)
    first = flow.handle(FailureReport("web-ci", "RuleCheck", "20261201.7", "https://example.test/run/7", LOG, "main"))
    before = priority_of(client, first.ref)
    say("1. new failure filed: %s, task %s; Priority right after the create call: %r" % (first.action, first.ref, before))
    started = time.monotonic()
    after = before
    while time.monotonic() - started < args.wait and after != "High":
        time.sleep(1.0)
        after = priority_of(client, first.ref)
    fired = after == "High"
    say("2. read back every second: Priority is %r after %.0f s; the Rule %s" % (after, time.monotonic() - started, "fired" if fired else "did NOT fire"))
    for s in client._data("GET", "/tasks/%s/stories" % first.ref, params={"opt_fields": "created_by.name,text,resource_subtype"}):
        say("   story: %s | %s | %s" % (s.get("resource_subtype"), (s.get("created_by") or {}).get("name"), (s.get("text") or "")[:160]))
    detail = client.get_task(first.ref, "custom_fields.name,custom_fields.gid,custom_fields.enum_options.name,custom_fields.enum_options.gid")
    field = next(f for f in detail["custom_fields"] if f["name"] == "Priority")
    low = next(o["gid"] for o in field["enum_options"] if o["name"] == "Low")
    client.set_custom_field(first.ref, field["gid"], low)
    again = flow.handle(FailureReport("web-ci", "RuleCheck", "20261201.8", "https://example.test/run/8", LOG.replace("16:00", "16:09"), "main"))
    held = None
    for _ in range(HOLD_SECONDS):
        time.sleep(1.0)
        held = priority_of(client, first.ref)
        if held != "Low":
            break
    say("3. Priority set to Low through the API, then the same failure filed again: %s, task %s (same task: %s); read every second for %d s, Priority ends as %r (the Rule is only for a task added, so it must stay Low)"
        % (again.action, again.ref, again.ref == first.ref, HOLD_SECONDS, held))
    ok = fired and again.ref == first.ref and held == "Low"
    say("result: %s" % ("every step behaved as written" if ok else "a step did not behave as written"))
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
