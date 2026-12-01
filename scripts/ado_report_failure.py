# LIFESPAN: permanent (reusable tooling of app/orchestration, see docs/orchestration.md)
"""Run as the last stage of an Azure Pipelines run, `condition: failed()`: read the run's timeline, take the log of every failed task and file one deduplicated Boards work item (and, when
ASANA_TOKEN and ASANA_PROJECT are set, one Asana task) per distinct failure.

It reads the pipeline's predefined variables (BUILD_BUILDID, BUILD_DEFINITIONNAME, BUILD_BUILDNUMBER, BUILD_SOURCEBRANCHNAME, SYSTEM_TEAMPROJECT, SYSTEM_COLLECTIONURI) and one secret,
ADO_PAT, which the pipeline maps in from a secret variable. Nothing is printed but the outcome lines. Exit 0 when every failure was filed, 1 when any could not be.

    python scripts/ado_report_failure.py --ledger-dir "$(Agent.HomeDirectory)/ticket-ledger"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestration.ado import AdoClient  # noqa: E402
from app.orchestration.asana import DEFAULT_BASE, AsanaClient  # noqa: E402
from app.orchestration.errors import OrchestrationError  # noqa: E402
from app.orchestration.failure_ticket import AdoSink, AsanaSink, FailureTicketFlow  # noqa: E402
from app.orchestration.ledger import Ledger  # noqa: E402
from app.orchestration.pipeline_report import reports_from_timeline  # noqa: E402


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    env = dict(os.environ if env is None else env)
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--ledger-dir", default=".ticket-ledger")
    p.add_argument("--work-item-type", default="Bug")
    p.add_argument("--open-state", default="Active")
    args = p.parse_args(argv)
    need = ["ADO_PAT", "BUILD_BUILDID", "SYSTEM_TEAMPROJECT", "SYSTEM_COLLECTIONURI"]
    missing = [n for n in need if not env.get(n)]
    if missing:
        print("missing from the environment: %s" % ", ".join(missing), file=sys.stderr)
        return 1
    org_url, project, build_id = env["SYSTEM_COLLECTIONURI"].rstrip("/"), env["SYSTEM_TEAMPROJECT"], int(env["BUILD_BUILDID"])
    ado = AdoClient(org_url, env["ADO_PAT"])
    run_url = "%s/%s/_build/results?buildId=%d" % (org_url, project, build_id)
    try:
        reports = reports_from_timeline(ado.timeline(project, build_id), lambda log_id: ado.build_log(project, build_id, log_id), pipeline=env.get("BUILD_DEFINITIONNAME", "pipeline"),
                                        run_id=env.get("BUILD_BUILDNUMBER", str(build_id)), run_url=run_url, branch=env.get("BUILD_SOURCEBRANCHNAME", ""))
    except OrchestrationError as exc:
        print("could not read the timeline: %s" % exc, file=sys.stderr)
        return 1
    Path(args.ledger_dir).mkdir(parents=True, exist_ok=True)
    flows = [FailureTicketFlow(Ledger(str(Path(args.ledger_dir) / "ado.db")), AdoSink(ado, project, work_item_type=args.work_item_type, open_state=args.open_state))]
    if env.get("ASANA_TOKEN") and env.get("ASANA_PROJECT"):
        flows.append(FailureTicketFlow(Ledger(str(Path(args.ledger_dir) / "asana.db")), AsanaSink(AsanaClient(env["ASANA_TOKEN"], env.get("ASANA_BASE", DEFAULT_BASE)), env["ASANA_PROJECT"])))
    print("%d failed task(s) in build %d" % (len(reports), build_id))
    bad = 0
    for report in reports:
        for flow in flows:
            try:
                out = flow.handle(report)
                print(json.dumps({"sink": flow.sink.name, "stage": report.stage, "action": out.action, "ref": out.ref, "occurrences": out.occurrences}))
            except OrchestrationError as exc:
                bad += 1
                print("could not file in %s: %s" % (flow.sink.name, exc), file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
