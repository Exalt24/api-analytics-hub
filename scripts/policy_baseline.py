# LIFESPAN: permanent
"""Compare each tenant's Conditional Access and Intune compliance policies with a baseline file and report the drift.

    python scripts/policy_baseline.py check --tenants tenants.json --baseline baseline.json [--format table|json] [--page-size 100] [--allow-host graph.microsoft.us]

tenants.json (docs/policy-baseline/tenants.sample.json):
    {"tenants": [{"name": "acme", "graph_url": "https://graph.microsoft.com", "token_env": "ACME_GRAPH_TOKEN"}]}
Each tenant's access token is read from the environment variable `token_env` names. THIS TOOL NEVER SIGNS IN: get a token with an app registration that has been granted
Policy.Read.All (Conditional Access) and DeviceManagementConfiguration.Read.All (Intune), both read only, and put it in the variable. It is never printed.

The checks and the baseline file are described in app/policy_baseline/baseline.py and docs/msp.md. Everything here is read only.

Exit 0: no drift. Exit 1: drift from the baseline. Exit 2: it could not run (a damaged file, a missing token variable). Exit 3: a tenant could not be read (a refused token, a throttle,
an answer that is not the documented shape); the other tenants are still reported.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.policy_baseline import BaselineError, GraphPolicyClient, check_tenants, load_baseline  # noqa: E402
from app.policy_baseline.graph import DEFAULT_HOSTS, checked_origin  # noqa: E402
from app.policy_baseline.report import exit_code, render_json, render_table  # noqa: E402


def load_tenants(path: str) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SystemExit("cannot read the tenants file: %s" % exc)
    rows = data.get("tenants") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise SystemExit("the tenants file must be an object with a non-empty list `tenants`")
    names = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"name", "graph_url", "token_env"} or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("name", "graph_url", "token_env")):
            raise SystemExit("each tenant needs name, graph_url and token_env (and nothing else)")
        if row["name"] in names:
            raise SystemExit("tenant %r is listed twice" % row["name"])
        names.add(row["name"])
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="read every tenant and report drift from the baseline")
    c.add_argument("--tenants", required=True)
    c.add_argument("--baseline", required=True)
    c.add_argument("--format", choices=("table", "json"), default="table")
    c.add_argument("--page-size", type=int, default=None, help="ask for this many Conditional Access policies per page ($top, 1 to 999); default: the server's own page size")
    c.add_argument("--allow-host", action="append", default=[], help="another Graph host to trust (a national cloud); graph.microsoft.com is always allowed")
    args = p.parse_args(argv)

    try:
        baseline = load_baseline(args.baseline)
    except (OSError, BaselineError) as exc:
        print("baseline: %s" % exc, file=sys.stderr)
        return 2
    rows = load_tenants(args.tenants)
    missing = [r["token_env"] for r in rows if not os.environ.get(r["token_env"])]
    if missing:
        print("these token variables are not set: %s" % ", ".join(sorted(set(missing))), file=sys.stderr)
        return 2
    hosts = DEFAULT_HOSTS | frozenset(args.allow_host)

    def factory(row):
        def make():
            return GraphPolicyClient(row["graph_url"], lambda: os.environ[row["token_env"]], allowed_hosts=hosts, page_size=args.page_size)
        return make

    try:
        for r in rows:  # a bad address stops the run before any call is made
            checked_origin(r["graph_url"], hosts)
        tenants = [(r["name"], factory(r)) for r in rows]
    except ValueError as exc:
        print("tenants: %s" % exc, file=sys.stderr)
        return 2
    results = asyncio.run(check_tenants(tenants, baseline))
    print(render_json(results) if args.format == "json" else render_table(results))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
