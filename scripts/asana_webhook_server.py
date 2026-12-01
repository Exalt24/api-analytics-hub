# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Serve the Asana webhook receiver and, with `--create`, register a webhook for a project against a public URL.

    ASANA_TOKEN=... python scripts/asana_webhook_server.py --db hooks.db --port 8765 --public-url https://example.trycloudflare.com --project 1200000000000001 --create --for 120

Asana must reach the target over the internet (it refuses `localhost`), so a tunnel is needed in front of --port. The hook id in the URL is random and made here, and a handshake is accepted only for it.
`--for` is the number of seconds to keep serving; 0 means until interrupted. When the run ends it prints how many events were handled, how many are dead lettered and whether the audit chain verifies.
The webhook is deleted at the end unless --keep is given (a webhook left behind for a stopped server is deleted by Asana after 24 hours, but an unused one still counts against its limits).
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

from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.resolution import TicketResolutionHandler  # noqa: E402
from app.orchestration.webhook import AsanaWebhookReceiver, serve  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", default="hooks.db")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--public-url", help="the https address the tunnel gives, without a path")
    p.add_argument("--project", help="the project (or task) gid to watch")
    p.add_argument("--create", action="store_true")
    p.add_argument("--keep", action="store_true")
    p.add_argument("--for", dest="seconds", type=float, default=0.0)
    p.add_argument("--hook-id")
    args = p.parse_args(argv)
    token = os.environ.get("ASANA_TOKEN", "")
    if not token:
        print("ASANA_TOKEN is not set", file=sys.stderr)
        return 1
    if args.create and not (args.public_url and args.project):
        print("--create needs --public-url and --project", file=sys.stderr)
        return 1
    ledger = Ledger(args.db)
    client = AsanaClient(token)
    hook_id = args.hook_id or secrets.token_urlsafe(24)
    ledger.register_hook(hook_id, args.project)
    server = serve(AsanaWebhookReceiver(ledger, TicketResolutionHandler(ledger, client)), "127.0.0.1", args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("serving on 127.0.0.1:%d, hook id registered (%d characters)" % (server.server_address[1], len(hook_id)))
    webhook_gid = None
    try:
        if args.create:
            hook = client.create_webhook(args.project, "%s/hooks/asana/%s" % (args.public_url.rstrip("/"), hook_id),
                                         filters=[{"resource_type": "task", "action": "changed"}, {"resource_type": "task", "action": "added"}, {"resource_type": "task", "action": "deleted"}])
            webhook_gid = hook["gid"]
            print("webhook %s created, active=%s" % (webhook_gid, hook.get("active")))
        deadline = time.monotonic() + args.seconds if args.seconds else None
        while deadline is None or time.monotonic() < deadline:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if webhook_gid and not args.keep:
            try:
                client.delete_webhook(webhook_gid)
                print("webhook %s deleted" % webhook_gid)
            except Exception as exc:  # noqa: BLE001
                print("could not delete webhook %s: %s" % (webhook_gid, type(exc).__name__), file=sys.stderr)
        server.shutdown()
        server.server_close()
    done, dead = len(ledger.events("done")), len(ledger.events("dead"))
    problems = ledger.verify_audit()
    print("events handled %d, dead lettered %d, audit rows %d, audit chain %s" % (done, dead, len(ledger.audit_rows()), "intact" if not problems else "BROKEN: %s" % problems[0]))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
