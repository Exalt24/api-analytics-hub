# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""One run of the Linear failure to ticket flow against a REAL Linear workspace, with the webhook receiver behind a public tunnel. Writes a plain record of what each step saw.

    LINEAR_API_KEY=... python scripts/linear_live_check.py --team ORC --public-url https://<tunnel> --port 8766 --out docs/test-runs/<date>-linear-live.txt

It needs a tunnel in front of --port (Linear needs a public HTTPS address): `cloudflared tunnel --url http://127.0.0.1:8766`. It creates labelled issues and one webhook in the team it is given, and
deletes the webhook at the end; the issues stay (their titles carry `[fp-...]` and the label `fp-...`), so the run can be read afterwards. The key is read from the environment and never printed;
the record names issue identifiers and counts, never a key or the webhook's signing secret.

Steps: who am I (the workspace's url key is printed, so a wrong workspace is visible); the budget headers; register the signing secret and the webhook; file a failure (one issue is created);
file it again (one comment, no second issue); close the issue through the API and wait for the signed event that tells the ledger; file it again (the issue is reopened); lose the ledger and file
it again (the issue is found again by its label); then three forged or old deliveries to the public address (a wrong signature, an old but correctly signed body, a repeated delivery id).
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.failure_ticket import FailureReport, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.linear import LinearClient, LinearSink  # noqa: E402
from app.orchestration.linear_webhook import LinearResolutionHandler, LinearWebhookReceiver  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402

LOG = "2026-12-01T10:00:01Z collected 12 items\n2026-12-01T10:00:02Z FAILED tests/test_regression.py::test_detector_speed - AssertionError: 2034 ms is past the limit 1625\nError: Process completed with exit code 1."


def wait_until(check: Callable[[], bool], seconds: float) -> float:
    """Poll once a second until check() is true; returns the seconds it took, or -1 when it never was."""
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        if check():
            return time.monotonic() - start
        time.sleep(1.0)
    return -1.0


def run(client: LinearClient, team_key: str, public_url: str | None, port: int, db: str, say: Callable[[str], None], wait_seconds: float = 40.0) -> bool:
    ledger = Ledger(db)
    secret = secrets.token_hex(16)
    hook_id = secrets.token_urlsafe(18)
    ledger.register_hook(hook_id)
    ledger.set_hook_secret(hook_id, secret)
    receiver = LinearWebhookReceiver(ledger, LinearResolutionHandler(ledger, client))
    server = serve(receiver, "127.0.0.1", port, prefix="linear")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = (public_url or "http://127.0.0.1:%d" % server.server_address[1]).rstrip("/")
    target = "%s/hooks/linear/%s" % (base, hook_id)
    webhook_id = None
    ok = True
    try:
        me = client.viewer()
        team = client.team_by_key(team_key)
        say("1. authenticated; workspace url key %r, team %s found: %s" % (me["organization"]["urlKey"], team_key, team is not None))
        if team is None:
            return False
        team_id = team["id"]
        say("   rate limit headers after the first calls: %s" % ", ".join("%s remaining %d" % (k, v[0]) for k, v in sorted(client.budget.items())))
        started = time.monotonic()
        webhook_id = client.create_webhook(target, team_id, secret, ["Issue"])
        say("2. webhook created in %.1f s (no handshake: the signing secret of %d characters was chosen here and given to webhookCreate)" % (time.monotonic() - started, len(secret)))
        flow = FailureTicketFlow(ledger, LinearSink(client, team_id), comment_gap=0)
        first = flow.handle(FailureReport("web-ci", "LinearCheck", "20261201.1", "https://example.test/run/1", LOG, "main"))
        issue = client.get_issue(first.ref)
        labelled = [i["id"] for i in client.iter_issues_with_label(team_id, "fp-" + first.fingerprint)]
        say("3. first failure: %s, issue %s, state %r, issues carrying the fingerprint label: %d" % (first.action, issue["identifier"], issue["state"]["name"], len(labelled)))
        again = flow.handle(FailureReport("web-ci", "LinearCheck", "20261201.2", "https://example.test/run/2", LOG.replace("10:00", "10:07"), "main"))
        labelled = [i["id"] for i in client.iter_issues_with_label(team_id, "fp-" + first.fingerprint)]
        say("4. same failure again: %s, occurrences %d, issues carrying the label: %d" % (again.action, again.occurrences, len(labelled)))
        ok = ok and first.action == "created" and again.ref == first.ref and len(labelled) == 1 and again.action == "commented"
        done = next(s for s in client.team_states(team_id) if s["type"] == "completed")
        client.update_issue(first.ref, stateId=done["id"])
        took = wait_until(lambda: ledger.ticket(first.fingerprint)["state"] == "closed", wait_seconds)
        say("5. the issue was moved to %r through the API; the signed webhook event reached the receiver and the ledger recorded it closed after %s (events handled %d, dead %d)"
            % (done["name"], "%.0f s" % took if took >= 0 else "never (waited %.0f s)" % wait_seconds, len(ledger.events("done")), len(ledger.events("dead"))))
        ok = ok and took >= 0
        back = flow.handle(FailureReport("web-ci", "LinearCheck", "20261201.3", "https://example.test/run/3", LOG.replace("10:00", "10:15"), "main"))
        now_state = client.get_issue(first.ref)["state"]
        say("6. the failure came back: %s, issue %s is now in %r (%s)" % (back.action, issue["identifier"], now_state["name"], now_state["type"]))
        ok = ok and back.action == "reopened" and now_state["type"] not in ("completed", "canceled")
        ledger_after_wipe = Ledger(":memory:")
        lost = FailureTicketFlow(ledger_after_wipe, LinearSink(client, team_id), comment_gap=0).handle(
            FailureReport("web-ci", "LinearCheck", "20261201.4", "https://example.test/run/4", LOG.replace("10:00", "10:30"), "main"))
        labelled = [i["id"] for i in client.iter_issues_with_label(team_id, "fp-" + first.fingerprint)]
        say("7. ledger lost: %s, ref is the same issue: %s, issues carrying the label: %d" % (lost.action, lost.ref == first.ref, len(labelled)))
        ok = ok and lost.ref == first.ref and len(labelled) == 1
        # forged and old deliveries to the public address, signed or not by us (the secret is ours: Linear never calls the URL first)
        stamp = int(time.time() * 1000)

        reach = target
        try:
            socket.gethostbyname(urlparse(target).hostname or "")
        except OSError:  # this machine's resolver has not learned a brand new tunnel name yet: the same receiver is then reached on its loopback address, and the record says so
            reach = "http://127.0.0.1:%d/hooks/linear/%s" % (server.server_address[1], hook_id)

        def post(body: dict, *, signature: str | None = None, delivery: str = "check-1") -> int:
            raw = json.dumps(body).encode()
            sig = signature or hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
            return httpx.post(reach, content=raw, headers={"Linear-Signature": sig, "Linear-Delivery": delivery, "Content-Type": "application/json"}, timeout=15).status_code

        event = {"action": "update", "type": "Issue", "data": {"id": first.ref}, "webhookTimestamp": stamp}
        forged, old = post(event, signature="0" * 64, delivery="check-forged"), post({**event, "webhookTimestamp": stamp - 600_000}, delivery="check-old")
        fresh, repeat = post(event, delivery="check-repeat"), post(event, delivery="check-repeat")
        say("8. to %s: wrong signature answered %d, a correctly signed body ten minutes old answered %d, a correctly signed fresh body answered %d and the same delivery id again %d"
            % ("the public address" if reach == target else "the receiver's loopback address (the public name did not resolve on this machine yet)", forged, old, fresh, repeat))
        ok = ok and (forged, old, fresh, repeat) == (401, 401, 200, 200)
        rows = [r["action"] for r in ledger.audit_rows()]
        say("9. audit chain of the receiver's ledger: %s (%d rows; refused bad signature %d, refused stale %d, duplicate %d)"
            % ("intact" if ledger.verify_audit() == [] else "BROKEN", len(rows), rows.count("refused_bad_signature"), rows.count("refused_stale"), rows.count("duplicate_delivery")))
        ok = ok and ledger.verify_audit() == [] and secret not in " ".join(str(dict(r)) for r in ledger.audit_rows())
    finally:
        if webhook_id:
            client.delete_webhook(webhook_id)
            say("10. webhook %s deleted" % webhook_id)
        server.shutdown()
        server.server_close()
    say("result: %s" % ("every step behaved as written" if ok else "a step did not behave as written"))
    return ok


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--team", required=True, help="the team key, for example ORC")
    p.add_argument("--public-url", required=True)
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--out", required=True)
    p.add_argument("--db", default="linear-live.db")
    args = p.parse_args(argv)
    key = os.environ.get("LINEAR_API_KEY", "")
    if not key:
        print("LINEAR_API_KEY is not set", file=sys.stderr)
        return 1
    lines: list[str] = []

    def say(text: str) -> None:
        lines.append(text)
        print(text, flush=True)

    client = LinearClient(key)
    ok = run(client, args.team, args.public_url, args.port, args.db, say)
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
