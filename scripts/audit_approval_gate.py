# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Audit an Azure DevOps environment's approval check, and optionally list or decide a pending approval.

    ADO_PAT=... python scripts/audit_approval_gate.py --org-url https://dev.azure.com/acme --project web --environment-id 4
    ADO_PAT=... python scripts/audit_approval_gate.py --org-url ... --project web --list-pending
    ADO_PAT=... python scripts/audit_approval_gate.py --org-url ... --project web --decide <approvalId> --status approved --comment "reviewed"

The audit exits 0 when the environment has an enabled approval check with approvers, the requester barred from approving their own run and a timeout, and 1 with the list of what is
missing otherwise, so a pipeline can refuse to deploy to an environment whose gate has been weakened. Rules: app/orchestration/gates.py. The token comes from ADO_PAT, never an argument.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.ado import AdoClient  # noqa: E402
from app.orchestration.errors import OrchestrationError  # noqa: E402
from app.orchestration.gates import audit_environment_checks  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--org-url", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--environment-id", type=int)
    p.add_argument("--list-pending", action="store_true")
    p.add_argument("--decide")
    p.add_argument("--status", choices=["approved", "rejected"])
    p.add_argument("--comment", default="")
    args = p.parse_args(argv)
    pat = os.environ.get("ADO_PAT", "")
    if not pat:
        print("ADO_PAT is not set", file=sys.stderr)
        return 2
    client = AdoClient(args.org_url, pat)
    try:
        if args.decide:
            if not args.status:
                print("--decide needs --status", file=sys.stderr)
                return 2
            print(json.dumps(client.decide_approval(args.project, args.decide, args.status, args.comment)))
            return 0
        if args.list_pending:
            for a in client.list_approvals(args.project):
                steps = a.get("steps") or [{}]
                print("%s pending, assigned to %s" % (a["id"], (steps[0].get("assignedApprover") or {}).get("uniqueName", "?")))
            return 0
        if args.environment_id is None:
            print("give --environment-id, --list-pending or --decide", file=sys.stderr)
            return 2
        problems = audit_environment_checks(client.check_configurations(args.project, args.environment_id))
    except OrchestrationError as exc:
        print("failed: %s" % exc, file=sys.stderr)
        return 2
    for problem in problems:
        print("GATE WEAK: %s" % problem)
    print("approval gate audit: %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
