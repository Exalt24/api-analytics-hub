"""Onboard one aquatics company from its company file alone.

    python analytics-engineering/aquatics/onboard.py --config analytics-engineering/aquatics/companies/northshore.json
    python analytics-engineering/aquatics/onboard.py --config ... --hub-dsn postgresql://analytics:analytics@127.0.0.1:5433/analytics   # also the hub tenant and its sync

The steps, in order: check the company file; generate the company's rows; replace that company's rows in `aq_raw` (and only that company's); `dbt build` of
`dbt_aquatics` (the models and every test); rebuild the per company schemas and roles (tenant_access.py) for every company; print the row count and checksum of the
company's raw tables and marts. With `--hub-dsn`, the hub side follows (hub_onboard.py): the tenant, an encrypted QuickBooks connection and one sync of the company's
invoices from a stand-in QuickBooks server into the hub's snapshots. No step names a company: the only new file for a new company is its JSON file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_aquatics as gen  # noqa: E402
import load  # noqa: E402
import pgdb  # noqa: E402
import tenant_access  # noqa: E402

DBT_DIR = Path(os.environ.get("AQ_DBT_DIR", HERE.parent / "dbt"))  # the two overrides are for mutation_check.py, which runs a copy of this folder
PROJECT =Path(os.environ.get("AQ_DBT_PROJECT", HERE.parent / "dbt_aquatics"))
DBT = DBT_DIR / ".venv" / ("Scripts/dbt.exe" if os.name == "nt" else "bin/dbt")

def code_hash() -> str:
    """One sha256 over every source file a company's onboarding runs: these scripts, the dbt project, the hub's app and its migrations. A company file, the manifest and the tests are not code."""
    repo = Path(os.environ.get("AQ_REPO_ROOT", HERE.parents[1]))
    h = hashlib.sha256()
    for root in (HERE, PROJECT, repo / "app", repo / "migrations"):
        for p in sorted(root.rglob("*")):
            parts = set(p.relative_to(root).parts)
            if not p.is_file() or parts & {"__pycache__", "target", "logs", "companies", ".pytest_cache", "dbt_packages"} or p.name == "manifest.json" or p.suffix == ".pyc" or p.name.startswith("test_"):
                continue
            h.update((root.name + "/" + str(p.relative_to(root)).replace("\\", "/")).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()

class OnboardingError(RuntimeError):
    pass


def dbt_env(dsn: str | None) -> dict[str, str]:
    env = dict(os.environ, DBT_USE_COLORS="0")
    u = urlparse(dsn or pgdb.DEFAULT_DSN)
    env.update(AE_PG_HOST=u.hostname or "127.0.0.1", AE_PG_PORT=str(u.port or 5441), AE_PG_PASSWORD=u.password or "ae")
    return env


def run_dbt(dsn: str | None = None) -> dict[str, int]:
    """`dbt build` of the aquatics project. Raises OnboardingError unless every model and test passed; returns the counts by status."""
    p = subprocess.run([str(DBT), "build", "--profiles-dir", str(DBT_DIR), "--project-dir", str(PROJECT), "--quiet"], cwd=PROJECT, env=dbt_env(dsn), capture_output=True, text=True, timeout=900)
    results = json.loads((PROJECT / "target" / "run_results.json").read_text(encoding="utf-8"))["results"]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    bad = [r["unique_id"] for r in results if r["status"] not in ("pass", "success")]
    if p.returncode != 0 or bad:
        raise OnboardingError("dbt build did not pass: " + ", ".join(bad[:5]) + " " + (p.stdout + p.stderr)[-600:])
    return counts


def onboard(config: Path, dsn: str | None = None, *, build: bool = True, hub_dsn: str | None = None) -> dict:
    cfg = gen.load_config(config)  # raises gen.ConfigError for a file that is not valid, before anything is touched
    rows = gen.build(cfg)
    report: dict = {"company_id": cfg["company_id"], "loaded": load.load_company(rows, cfg["company_id"], dsn)}
    if build:
        report["dbt"] = run_dbt(dsn)
    conn = pgdb.connect(dsn)
    try:
        with conn.cursor() as cur:
            report["tenant_schemas"] = tenant_access.expose_all(cur)
            report["fingerprint"] = tenant_access.company_fingerprint(cur, cfg["company_id"])
    finally:
        conn.close()
    if hub_dsn:
        import hub_onboard

        report["hub"] = hub_onboard.onboard_hub(hub_dsn, cfg, rows)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config")
    ap.add_argument("--dsn", help="the warehouse (default: the throwaway container on port 5441)")
    ap.add_argument("--hub-dsn", help="the hub database; when given, the hub tenant, its connection and one sync follow")
    ap.add_argument("--skip-dbt", action="store_true")
    ap.add_argument("--code-hash", action="store_true", help="print the hash of the source files an onboarding runs, and stop")
    args = ap.parse_args()
    if args.code_hash:
        print(code_hash())
        return 0
    if not args.config:
        ap.error("--config is required")
    try:
        report = onboard(Path(args.config), args.dsn, build=not args.skip_dbt, hub_dsn=args.hub_dsn)
    except (gen.ConfigError, OnboardingError) as exc:
        print("not onboarded: %s" % exc, file=sys.stderr)
        return 2
    fp = report["fingerprint"]
    print(f"company {report['company_id']}: loaded {sum(report['loaded'].values())} raw rows")
    if "dbt" in report:
        print("dbt build: " + ", ".join(f"{k} {v}" for k, v in sorted(report["dbt"].items())))
    print("tenant schemas: " + ", ".join(sorted(report["tenant_schemas"])))
    print("raw   rows %d  checksum %s" % fp["raw_total"])
    print("marts rows %d  checksum %s" % fp["marts_total"])
    if "hub" in report:
        print("hub: " + json.dumps(report["hub"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())




