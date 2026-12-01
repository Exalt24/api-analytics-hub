# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""One run of the Asana failure to ticket flow against a REAL Asana workspace, with the webhook receiver behind a public tunnel. Writes a plain record of what each step saw.

    ASANA_TOKEN=... python scripts/asana_live_check.py --project <gid> --public-url https://<tunnel> --port 8765 --out docs/test-runs/<date>-asana-live.txt

It needs a tunnel in front of --port (Asana refuses `localhost`): `cloudflared tunnel --url http://127.0.0.1:8765`. It creates tasks and one webhook in the project it is given and deletes the webhook at
the end; the tasks stay, so the run can be read afterwards. The token is read from the environment and never printed. The record names task gids and counts, never a token or a webhook secret.

Steps: who am I; register and create the webhook (the real handshake); file a failure (one task is created); file it again (one comment, no second task); complete the task through the API and wait for
the real webhook event that tells the ledger; file it again (the task is reopened); lose the ledger and file it again (the task is found again by its fingerprint tag, no second task); then read the free tier's
rate limit: send requests until Asana answers 429 and record the Retry-After it sent.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.failure_ticket import AsanaSink, FailureReport, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.resolution import TicketResolutionHandler  # noqa: E402
from app.orchestration.webhook import AsanaWebhookReceiver, serve  # noqa: E402

LOG = "2026-12-01T10:00:01Z collected 12 items\n2026-12-01T10:00:02Z FAILED tests/test_regression.py::test_detector_speed - AssertionError: 2034 ms is past the limit 1625\nError: Process completed with exit code 1."


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--project", required=True)
    p.add_argument("--public-url", required=True)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--out", required=True)
    p.add_argument("--db", default="asana-live.db")
    args = p.parse_args(argv)
    token = os.environ.get("ASANA_TOKEN", "")
    if not token:
        print("ASANA_TOKEN is not set", file=sys.stderr)
        return 1
    lines: list[str] = []

    def say(text: str) -> None:
        lines.append(text)
        print(text, flush=True)

    ledger = Ledger(args.db)
    client = AsanaClient(token)
    sink = AsanaSink(client, args.project)
    flow = FailureTicketFlow(ledger, sink, comment_gap=0)
    hook_id = secrets.token_urlsafe(24)
    ledger.register_hook(hook_id, args.project)
    server = serve(AsanaWebhookReceiver(ledger, TicketResolutionHandler(ledger, client)), "127.0.0.1", args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webhook_gid = None
    ok = True
    try:
        me = client.me()
        say("1. authenticated as gid %s (a personal access token, free plan)" % me["gid"])
        started = time.monotonic()
        hook = client.create_webhook(args.project, "%s/hooks/asana/%s" % (args.public_url.rstrip("/"), hook_id), filters=[{"resource_type": "task", "action": "changed"}])
        webhook_gid = hook["gid"]
        say("2. webhook %s created after the real handshake in %.1f s; active=%s; a secret of %d characters is stored" % (webhook_gid, time.monotonic() - started, hook.get("active"),
                                                                                                                    len(ledger.hook(hook_id)["secret"] or "")))
        report = FailureReport("web-ci", "RegressionGate", "20261201.1", "https://example.test/run/1", LOG, "main")
        first = flow.handle(report)
        task = client.get_task(first.ref, "name,completed,permalink_url")
        say("3. first failure: %s, task %s, name %r, completed=%s" % (first.action, first.ref, task["name"], task["completed"]))
        again = flow.handle(FailureReport("web-ci", "RegressionGate", "20261201.2", "https://example.test/run/2", LOG.replace("10:00", "10:07"), "main"))
        tasks = [t for t in client.iter_project_tasks(args.project, "name,completed") if first.fingerprint in t["name"]]
        say("4. same failure again: %s, occurrences %d, tasks in the project carrying the fingerprint: %d" % (again.action, again.occurrences, len(tasks)))
        ok = ok and first.action == "created" and again.ref == first.ref and len(tasks) == 1
        client.update_task(first.ref, completed=True)
        say("5. the task was completed through the API; waiting for Asana's webhook event to reach the receiver")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and ledger.ticket(first.fingerprint)["state"] != "closed":
            time.sleep(1)
        state = ledger.ticket(first.fingerprint)["state"]
        say("   ledger state after the event: %s (waited %.0f s); events handled %d, dead %d" % (state, 120 - (deadline - time.monotonic()), len(ledger.events("done")), len(ledger.events("dead"))))
        ok = ok and state == "closed"
        back = flow.handle(FailureReport("web-ci", "RegressionGate", "20261201.3", "https://example.test/run/3", LOG.replace("10:00", "10:20"), "main"))
        say("6. the failure came back: %s, task %s completed=%s" % (back.action, back.ref, client.get_task(back.ref, "completed")["completed"]))
        ok = ok and back.action == "reopened" and back.ref == first.ref
        ledger2 = Ledger(":memory:")
        found = FailureTicketFlow(ledger2, sink, comment_gap=0).handle(FailureReport("web-ci", "RegressionGate", "20261201.4", "https://example.test/run/4", LOG.replace("10:00", "10:31"), "main"))
        tasks = [t for t in client.iter_project_tasks(args.project, "name,completed") if first.fingerprint in t["name"]]
        say("7. ledger lost: %s, ref %s (same task: %s), tasks carrying the fingerprint: %d" % (found.action, found.ref, found.ref == first.ref, len(tasks)))
        ok = ok and found.ref == first.ref and len(tasks) == 1
        hit_429, waits, sent = 0, [], 0
        with httpx.Client(headers={"Authorization": "Bearer " + token}, timeout=20) as raw:
            for _ in range(260):
                r = raw.get("https://app.asana.com/api/1.0/users/me")
                sent += 1
                if r.status_code == 429:
                    hit_429 += 1
                    waits.append(r.headers.get("Retry-After"))
                    if hit_429 >= 3:
                        break
        say("8. rate limit probe: %d requests sent, %d answered 429, Retry-After values %s" % (sent, hit_429, waits))
        if waits and waits[0] is not None:
            time.sleep(min(float(waits[0]), 60))
        say("   after waiting the advised time the client's next call: %s" % ("answered" if client.me()["gid"] else "refused"))
        problems = ledger.verify_audit()
        say("9. audit chain of the receiver's ledger: %s (%d rows)" % ("intact" if not problems else "BROKEN: " + problems[0], len(ledger.audit_rows())))
        ok = ok and not problems
    finally:
        if webhook_gid:
            try:
                client.delete_webhook(webhook_gid)
                say("10. webhook %s deleted" % webhook_gid)
            except Exception as exc:  # noqa: BLE001
                say("10. webhook %s could not be deleted: %s" % (webhook_gid, type(exc).__name__))
        server.shutdown()
        server.server_close()
        say("result: %s" % ("every step behaved as written" if ok else "AT LEAST ONE STEP DID NOT BEHAVE AS WRITTEN"))
        Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
