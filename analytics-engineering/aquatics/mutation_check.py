#!/usr/bin/env python
"""Break the guards of the generator, the tenant access and the onboarding one at a time, in a private copy, and demand that a test goes red each time.

The same method as ../reconcile/mutation_check.py. Each mutant changes one line of one script (a validation switched off, a company filter dropped, a grant widened, a tenant id
that no longer depends on the company, an invoice voided no longer); the copy is run against the tests, and a mutant no test notices means a guard that could be deleted without
anyone knowing. The working tree is not edited. The dbt tests have their own harness (../dbt_aquatics/mutation_check.py).

    python analytics-engineering/aquatics/mutation_check.py                  # all of them (about 10 minutes with both databases up)
    python analytics-engineering/aquatics/mutation_check.py --group offline  # the generator and schema guards: no database, seconds
    python analytics-engineering/aquatics/mutation_check.py --group db --part 1/2   # the tenant and hub guards, half at a time
    python analytics-engineering/aquatics/mutation_check.py --list

The `offline` group runs test_generator.py (the manifest byte comparison is left out, so the rules themselves have to notice). The `db` group runs test_second_company.py
against the warehouse (port 5441) and the hub database (port 5433), which must both be running; it drops their aquatics schemas and the hub's public schema, like the test does.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANALYTICS = HERE.parent
REPO = ANALYTICS.parent

SCHEMA_VIEW = """cur.execute(f"create view {q(schema)}.{q(t)} as select * from {q(marts_schema)}.{q(t)} where company_id = '{company_id}'")"""
GRANTS = """    cur.execute(f"grant usage on schema {q(schema)} to {q(role)}")
    cur.execute(f"grant select on all tables in schema {q(schema)} to {q(role)}")"""

# (name, file, old text, new text, group); the old text must appear exactly once
MUTANTS = [
    # ---- the company file and the generator (offline)
    ("company id accepts any text", "generate_aquatics.py", 'COMPANY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")', 'COMPANY_ID_RE = re.compile(r"^.{1,60}$")', "offline"),
    ("history may start on any weekday", "generate_aquatics.py", "    if start.weekday() != 0:", "    if False:", "offline"),
    ("a short history is accepted", "generate_aquatics.py", "    if (as_of - start).days < 2 * TERM_DAYS:", "    if False:", "offline"),
    ("a location id may belong to another company", "generate_aquatics.py", 'if not lid.startswith(cfg["code"] + "-") or lid in seen or', "if lid in seen or", "offline"),
    ("a location id may repeat", "generate_aquatics.py", 'if not lid.startswith(cfg["code"] + "-") or lid in seen or', 'if not lid.startswith(cfg["code"] + "-") or', "offline"),
    ("a scale value may be negative", "generate_aquatics.py", " or isinstance(v, bool) or v < 0]", " or isinstance(v, bool)]", "offline"),
    ("a scale value may be a fraction", "generate_aquatics.py", "or not isinstance(v, int) or", "or", "offline"),
    ("an unknown scale name is accepted", "generate_aquatics.py", "[k for k, v in scale.items() if k not in DEFAULT_SCALE or", "[k for k, v in scale.items() if", "offline"),
    ("a guard works after the certification expired", "generate_aquatics.py", "or valid_until[g] < day or week_count", "or week_count", "offline"),
    ("an emergency visit is billed once", "generate_aquatics.py", '"emergency": 2 * pool["rate"]', '"emergency": pool["rate"]', "offline"),
    ("a repeat visit is billed", "generate_aquatics.py", '"repeat": 0, "emergency"', '"repeat": pool["rate"], "emergency"', "offline"),
    ("no invoice is ever void", "generate_aquatics.py", '("open" if r < 0.97 else "void")', '("open" if r < 0.97 else "open")', "offline"),
    ("no class is cancelled for weather", "generate_aquatics.py", "if rng.random() < 0.015:", "if rng.random() < 0.0:", "offline"),
    ("no certification sits on a status boundary", "generate_aquatics.py", "if pins[0] % 4 == 0:", "if False:", "offline"),
    ("a child carries a surname field", "schema.py", '"first_name", "birth_year", "level", "parent_customer_id")', '"first_name", "last_name", "birth_year", "level", "parent_customer_id")', "offline"),
    ("a child gets a real looking name", "generate_aquatics.py", "f\"Child {int(kid['id'].rsplit('C', 1)[1]):04d}\"", "\"Olivia\"", "offline"),
    ("the tenant names accept any company id", "tenant_access.py", "    if not gen.COMPANY_ID_RE.match(company_id):", "    if False:", "offline"),
    # ---- the tenant access, the load and the checksums (warehouse tests)
    ("a company view stops filtering by company", "tenant_access.py", SCHEMA_VIEW, SCHEMA_VIEW.replace(" where company_id = '{company_id}'", ""), "db"),
    ("a reader may read the shared marts and the raw rows", "tenant_access.py", """        cur.execute(f"revoke all on schema {q(s)} from {q(role)}")""",
     """        cur.execute(f"grant usage on schema {q(s)} to {q(role)}")
        cur.execute(f"grant select on all tables in schema {q(s)} to {q(role)}")""", "db"),
    ("every company schema is open to everyone", "tenant_access.py", GRANTS, GRANTS.replace("to {q(role)}", "to public"), "db"),
    ("a reader may change its views", "tenant_access.py", """grant select on all tables in schema {q(schema)} to {q(role)}""", """grant all on all tables in schema {q(schema)} to {q(role)}""", "db"),
    ("only the first company gets its schema", "tenant_access.py", "for (c,) in cur.fetchall()}", "for (c,) in cur.fetchall()[:1]}", "db"),
    ("the views are not rebuilt after the models", "onboard.py", 'report["tenant_schemas"] = tenant_access.expose_all(cur)', 'report["tenant_schemas"] = {}', "db"),
    ("the checksum reads the other companies", "tenant_access.py", "where company_id = %s) as t\", (company_id,))", "where company_id <> %s) as t\", (company_id,))", "db"),
    ("a load deletes every company's rows", "load.py", """cur.execute(f"delete from {fq} where company_id = %s", (company_id,))""", """cur.execute(f"delete from {fq} where company_id <> %s", (company_id,))""", "db"),
    # ---- the hub side (warehouse and hub tests)
    ("every company gets the same hub tenant", "hub_onboard.py", '"analytics-hub:tenant:" + slug', '"analytics-hub:tenant:"', "db"),
    ("a credential is bound to nothing in particular", "hub_onboard.py", 'CredentialCipher.aad(str(tid), str(cid), c["platform"])', 'CredentialCipher.aad("t", "c", "p")', "db"),
    ("the sync window skips the first months", "hub_onboard.py", 'start, end = date.fromisoformat(cfg["history_start"]), ', 'start, end = date.fromisoformat(cfg["as_of"]) - timedelta(days=40), ', "db"),
    ("void invoices are served as live", "hub_onboard.py", 'voided=inv["voided"]', "voided=False", "db"),
    ("invoice totals are served a tenth too high", "hub_onboard.py", '"total": Decimal(r[6]) / 100, "voided"', '"total": Decimal(r[6]) / 10, "voided"', "db"),
]


def run_tests(copy: Path, group: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, AQ_REPO_ROOT=str(REPO), AQ_DBT_DIR=str(ANALYTICS / "dbt"), AQ_DBT_PROJECT=str(ANALYTICS / "dbt_aquatics"), AQ_REQUIRE_SERVICES="1",
               PYTHONPATH=str(copy), PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = str(ANALYTICS / "dbt" / ".venv" / "Scripts") + os.pathsep + env.get("PATH", "")
    if group == "offline":
        args = ["test_generator.py", "--deselect", "test_generator.py::test_two_builds_give_the_same_bytes_and_match_the_manifest"]
    else:
        args = ["test_second_company.py"]
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *args], cwd=copy, env=env, capture_output=True, text=True, timeout=500)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--group", choices=["offline", "db"])
    ap.add_argument("--part", help="e.g. 1/2")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    mutants = [m for m in MUTANTS if not args.group or m[4] == args.group]
    if args.part:
        i, n = (int(x) for x in args.part.split("/"))
        mutants = mutants[(i - 1) * len(mutants) // n: i * len(mutants) // n]
    if args.list:
        for name, f, _o, _n, g in mutants:
            print(f"{g:8} {f:22} {name}")
        print(f"{len(mutants)} mutants")
        return 0
    work = Path(tempfile.mkdtemp(prefix="aq_py_mut_"))
    caught = missed = broken = 0
    try:
        def fresh(tag: str) -> Path:
            d = work / tag
            shutil.copytree(HERE, d, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
            return d

        for group in sorted({m[4] for m in mutants}):
            base = run_tests(fresh("base_" + group), group)
            tail = (base.stdout.strip().splitlines() or [base.stderr[-200:]])[-1]
            print(f"BASELINE {group}: {'green' if base.returncode == 0 else 'NOT GREEN'}: {tail}", flush=True)
            if base.returncode != 0:
                return 1
        for k, (name, fname, old, new, group) in enumerate(mutants, 1):
            d = fresh(f"m{k}")
            text = (d / fname).read_text(encoding="utf-8")
            if text.count(old) != 1:
                print(f"BROKEN MUTANT {name}: the text to replace appears {text.count(old)} times in {fname}")
                broken += 1
                continue
            (d / fname).write_text(text.replace(old, new), encoding="utf-8")
            p = run_tests(d, group)
            failed = [ln for ln in p.stdout.splitlines() if ln.startswith(("FAILED", "ERROR"))]
            ok = p.returncode != 0
            caught += ok
            missed += not ok
            print(f"{'CAUGHT' if ok else 'MISSED'} [{group}] {name}" + (f": {failed[0][:120]}" if failed else ""), flush=True)
            shutil.rmtree(d, ignore_errors=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{caught} of {len(mutants)} mutants caught" + (f", {missed} missed" if missed else "") + (f", {broken} broken" if broken else ""))
    return 1 if (missed or broken) else 0


if __name__ == "__main__":
    sys.exit(main())

