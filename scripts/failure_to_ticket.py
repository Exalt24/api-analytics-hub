# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""A failure log in, one deduplicated ticket out, in Asana, Azure DevOps Boards or Jira.

    ASANA_TOKEN=... python scripts/failure_to_ticket.py --sink asana --asana-project 1200000000000001 --log build.log --pipeline web-ci --stage tests --run-id 41 --run-url https://...
    ADO_PAT=...     python scripts/failure_to_ticket.py --sink ado --ado-org-url https://dev.azure.com/acme --ado-project web --log build.log --pipeline web-ci --stage tests --run-id 41 --run-url https://...
    JIRA_EMAIL=... JIRA_API_TOKEN=... python scripts/failure_to_ticket.py --sink jira --jira-url https://acme.atlassian.net --jira-project OPS --log build.log --pipeline web-ci --stage tests --run-id 41 --run-url https://...

The token (and, for Jira, the account email) comes from the environment, never an argument, and is never printed. One ledger file per sink lives in --ledger-dir (default `.ticket-ledger`). It prints one JSON line:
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
from app.orchestration.jira import JiraClient, JiraSink  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402


def build_flow(args: argparse.Namespace) -> FailureTicketFlow:
    Path(args.ledger_dir).mkdir(parents=True, exist_ok=True)
    ledger = Ledger(str(Path(args.ledger_dir) / ("%s.db" % args.sink)))
    if args.sink == "asana":
        client = AsanaClient(os.environ["ASANA_TOKEN"], args.asana_base)
        sink = AsanaSink(client, args.asana_project, occurrence_field_gid=args.asana_occurrence_field)
    elif args.sink == "jira":
        client = JiraClient(args.jira_url, os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"])
        sink = JiraSink(client, args.jira_project, issue_type=args.jira_type)
    else:
        client = AdoClient(args.ado_org_url, os.environ["ADO_PAT"])
        sink = AdoSink(client, args.ado_project, work_item_type=args.ado_type, open_state=args.ado_open_state)
    return FailureTicketFlow(ledger, sink, comment_gap=args.comment_gap)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--sink", choices=["asana", "ado", "jira"], required=True)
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
    p.add_argument("--jira-url", help="https://<site>.atlassian.net")
    p.add_argument("--jira-project", help="the project key")
    p.add_argument("--jira-type", default="Bug")
    args = p.parse_args(argv)
    for env_name in {"asana": ("ASANA_TOKEN",), "ado": ("ADO_PAT",), "jira": ("JIRA_EMAIL", "JIRA_API_TOKEN")}[args.sink]:
        if not os.environ.get(env_name):
            print("%s is not set" % env_name, file=sys.stderr)
            return 1
    wanted = {"asana": (args.asana_project,), "ado": (args.ado_org_url, args.ado_project), "jira": (args.jira_url, args.jira_project)}[args.sink]
    if not all(wanted):
        print("the sink's project arguments are missing", file=sys.stderr)
        return 1
    text = sys.stdin.read() if args.log == "-" else Path(args.log).read_text(encoding="utf-8-sig", errors="replace")
    report = FailureReport(args.pipeline, args.stage, args.run_id, args.run_url, text, args.branch)
    try:
        out = build_flow(args).handle(report)
    except OutcomeUnknown as exc:
        print("the create's outcome is unknown: %s" % exc, file=sys.stderr)
        return 4
    except (OrchestrationError, ValueError) as exc:
        print("failed: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps({"action": out.action, "fingerprint": out.fingerprint, "ref": out.ref, "occurrences": out.occurrences}))
    return 3 if out.action == "deferred" else 0


if __name__ == "__main__":
    sys.exit(main())
