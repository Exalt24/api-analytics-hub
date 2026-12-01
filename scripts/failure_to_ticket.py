# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""A failure log in, one deduplicated ticket out, in Asana or Azure DevOps Boards.

    ASANA_TOKEN=... python scripts/failure_to_ticket.py --sink asana --asana-project 1200000000000001 --log build.log --pipeline web-ci --stage tests --run-id 41 --run-url https://...
    ADO_PAT=...     python scripts/failure_to_ticket.py --sink ado --ado-org-url https://dev.azure.com/acme --ado-project web --log build.log --pipeline web-ci --stage tests --run-id 41 --run-url https://...

The token comes from the environment, never an argument, and is never printed. One ledger file per sink lives in --ledger-dir (default `.ticket-ledger`). It prints one JSON line:
{"action": "created|commented|reopened|counted|deferred", "fingerprint": ..., "ref": ..., "occurrences": ...}. Exit codes: 0 done, 3 deferred (another worker is creating this ticket: run again
after about 30 seconds), 4 the create's outcome is unknown (the ticket may exist: run again after about 30 seconds and it is found by its tag), 1 any other failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.ado import AdoClient  # noqa: E402
from app.orchestration.asana import AsanaClient  # noqa: E402
from app.orchestration.errors import OrchestrationError, OutcomeUnknown  # noqa: E402
from app.orchestration.failure_ticket import AdoSink, AsanaSink, FailureReport, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402


def build_flow(args: argparse.Namespace) -> FailureTicketFlow:
    Path(args.ledger_dir).mkdir(parents=True, exist_ok=True)
    ledger = Ledger(str(Path(args.ledger_dir) / ("%s.db" % args.sink)))
    if args.sink == "asana":
        client = AsanaClient(os.environ["ASANA_TOKEN"], args.asana_base)
        sink = AsanaSink(client, args.asana_project, occurrence_field_gid=args.asana_occurrence_field)
    else:
        client = AdoClient(args.ado_org_url, os.environ["ADO_PAT"])
        sink = AdoSink(client, args.ado_project, work_item_type=args.ado_type, open_state=args.ado_open_state)
    return FailureTicketFlow(ledger, sink, comment_gap=args.comment_gap)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--sink", choices=["asana", "ado"], required=True)
    p.add_argument("--log", required=True, help="the failure log file, or - for standard input")
    p.add_argument("--pipeline", required=True)
    p.add_argument("--stage", required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--run-url", required=True)
    p.add_argument("--branch", default="")
    p.add_argument("--ledger-dir", default=".ticket-ledger")
    p.add_argument("--comment-gap", type=float, default=600.0)
    p.add_argument("--asana-base", default="https://app.asana.com/api/1.0")
    p.add_argument("--asana-project")
    p.add_argument("--asana-occurrence-field")
    p.add_argument("--ado-org-url")
    p.add_argument("--ado-project")
    p.add_argument("--ado-type", default="Bug")
    p.add_argument("--ado-open-state", default="Active")
    args = p.parse_args(argv)
    env_name = "ASANA_TOKEN" if args.sink == "asana" else "ADO_PAT"
    if not os.environ.get(env_name):
        print("%s is not set" % env_name, file=sys.stderr)
        return 1
    if (args.sink == "asana" and not args.asana_project) or (args.sink == "ado" and not (args.ado_org_url and args.ado_project)):
        print("the sink's project arguments are missing", file=sys.stderr)
        return 1
    text = sys.stdin.read() if args.log == "-" else Path(args.log).read_text(encoding="utf-8", errors="replace")
    report = FailureReport(args.pipeline, args.stage, args.run_id, args.run_url, text, args.branch)
    try:
        out = build_flow(args).handle(report)
    except OutcomeUnknown as exc:
        print("the create's outcome is unknown: %s" % exc, file=sys.stderr)
        return 4
    except OrchestrationError as exc:
        print("failed: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps({"action": out.action, "fingerprint": out.fingerprint, "ref": out.ref, "occurrences": out.occurrences}))
    return 3 if out.action == "deferred" else 0


if __name__ == "__main__":
    sys.exit(main())
