# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Serve the Jira Cloud webhook receiver, so closing or deleting an issue in Jira is known to the ticket ledger `failure_to_ticket.py --sink jira` writes.

    JIRA_EMAIL=... JIRA_API_TOKEN=... JIRA_WEBHOOK_SECRET=... python scripts/jira_webhook_server.py --jira-url https://acme.atlassian.net --port 8766

Run it once and it prints the address to give Jira (Settings, System, WebHooks): a tunnel or a host in front of --port, then `/hooks/jira/<hook id>`, with the same
secret as JIRA_WEBHOOK_SECRET and the events "issue updated" and "issue deleted". The hook id is made on the first run and kept beside the ledger, so the address
stays the same across restarts. `--for` is the number of seconds to keep serving; 0 means until interrupted. When the run ends it prints how many deliveries were
handled, how many are dead lettered and whether the audit chain verifies. A status in Jira's "done" category closes the ledger ticket, so the same failure coming
back reopens it; a deleted issue is forgotten, so the next failure makes a new one.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.jira import JiraClient  # noqa: E402
from app.orchestration.jira_webhook import JiraResolutionHandler, JiraWebhookReceiver  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--jira-url", required=True, help="https://<site>.atlassian.net")
    p.add_argument("--ledger-dir", default=".ticket-ledger", help="the directory failure_to_ticket.py writes its ledgers in")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--for", dest="seconds", type=float, default=0.0)
    args = p.parse_args(argv)
    missing = [n for n in ("JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_WEBHOOK_SECRET") if not os.environ.get(n)]
    if missing:
        print("set %s" % " and ".join(missing), file=sys.stderr)
        return 1
    directory = Path(args.ledger_dir)
    directory.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(str(directory / "jira.db"))
    kept = directory / "jira.hook"
    hook_id = kept.read_text(encoding="utf-8").strip() if kept.exists() else secrets.token_urlsafe(24)
    kept.write_text(hook_id, encoding="utf-8")
    ledger.register_hook(hook_id, "jira")
    ledger.set_hook_secret(hook_id, os.environ["JIRA_WEBHOOK_SECRET"])
    client = JiraClient(args.jira_url, os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"])
    server = serve(JiraWebhookReceiver(ledger, JiraResolutionHandler(ledger, client)), "127.0.0.1", args.port, prefix="jira")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("serving; give Jira the address <your public address>/hooks/jira/%s (port %d here)" % (hook_id, server.server_address[1]), flush=True)
    try:
        deadline = time.monotonic() + args.seconds if args.seconds else None
        while deadline is None or time.monotonic() < deadline:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    done, dead = len(ledger.events("done")), len(ledger.events("dead"))
    problems = ledger.verify_audit()
    print("deliveries handled %d, dead lettered %d, audit rows %d, audit chain %s" % (done, dead, len(ledger.audit_rows()), "intact" if not problems else "BROKEN: %s" % problems[0]))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
