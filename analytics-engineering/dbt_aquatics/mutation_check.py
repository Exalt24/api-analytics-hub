#!/usr/bin/env python
"""Break every dbt test of the aquatics project one at a time and demand that THAT test goes red.

The same method as ../dbt/mutation_check.py. A mutant is either a change to a COPY of the raw tables (a duplicated row, a null, a value outside the list, an orphan key, an
invoice a cent off) or an edit to a COPY of the dbt project (a column dropped from a mart, a rate doubled, a boundary moved). It is built into the `ae_mut_aqua` schemas with
`dbt build --target mut`, which never touches the real marts, and the test named for it must come back failed. The working tree is not edited.

    python analytics-engineering/dbt_aquatics/mutation_check.py            # every mutant
    python analytics-engineering/dbt_aquatics/mutation_check.py --part 1/3 # a third of them, for the 10 minute foreground limit
    python analytics-engineering/dbt_aquatics/mutation_check.py --list     # the mutants and the tests each one is meant to turn red

Exit 1 if the unmutated copy is not green, if a test has no mutant, or if a mutant leaves its test green. The mutants of the staging tests are generated from the same
table list that wrote the tests (aquatics/staging_tests.json); the mart mutants wrap each model's last line `select * from final` in a duplicated or a patched row.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
AQ = HERE.parent / "aquatics"
DBT_DIR = HERE.parent / "dbt"
DBT = DBT_DIR / ".venv" / ("Scripts/dbt.exe" if os.name == "nt" else "bin/dbt")
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
sys.path.insert(0, str(AQ))
from schema import PRIMARY_KEY, RAW_TABLES  # noqa: E402

RAW = "aq_raw_mut"
MUT_MARTS = "ae_mut_aqua"
SPEC = json.loads((AQ / "staging_tests.json").read_text(encoding="utf-8"))


def first(t: str) -> str:
    return f"{PRIMARY_KEY[t]} = (select min({PRIMARY_KEY[t]}) from {RAW}.{t})"


def M(name, claims, raw=None, edit=None, mart=None):
    return {"name": name, "claims": claims, "raw": raw or [], "edit": edit, "mart": mart}


def staging_mutants() -> list[dict]:
    out = []
    for t in RAW_TABLES:
        pk = PRIMARY_KEY[t]
        out.append(M(f"{t}: a row twice", [f"unique_stg_aq__{t}_{pk}"], [f"insert into {RAW}.{t} select * from {RAW}.{t} where {first(t)}"]))
        out.append(M(f"{t}: a row with no key", [f"not_null_stg_aq__{t}_{pk}"], [f"update {RAW}.{t} set {pk} = null where {first(t)}"]))
    for t, col, parent in SPEC["fks"]:
        out.append(M(f"{t}.{col}: points at a row that does not exist", [f"relationships_stg_aq__{t}_{col}__"], [f"update {RAW}.{t} set {col} = 'NOPE-999' where {first(t)}"]))
    for t, col, _vals in SPEC["enums"]:
        out.append(M(f"{t}.{col}: a value outside the list", [f"accepted_values_stg_aq__{t}_{col}__"], [f"update {RAW}.{t} set {col} = 'bogus' where {first(t)}"]))
    for t, col in SPEC["notnull"]:
        out.append(M(f"{t}.{col}: empty", [f"not_null_stg_aq__{t}_{col}"], [f"update {RAW}.{t} set {col} = null where {first(t)}"]))
    return out


# (model, column, kind, value) for the marts' generic tests; kind dup breaks uniqueness, null empties the column, value puts a made up value in it
MART_PATCHES = [
    ("dim_location", "location_id", "dup", "unique_dim_location_location_id"),
    ("dim_location", "location_id", "null", "not_null_dim_location_location_id"),
    ("dim_customer", "customer_id", "dup", "unique_dim_customer_customer_id"),
    ("dim_customer", "customer_id", "null", "not_null_dim_customer_customer_id"),
    ("dim_customer", "location_id", "value", "relationships_dim_customer_location_id__"),
    ("fct_enrolments", "enrolment_id", "dup", "unique_fct_enrolments_enrolment_id"),
    ("fct_enrolments", "enrolment_id", "null", "not_null_fct_enrolments_enrolment_id"),
    ("fct_enrolments", "location_id", "value", "relationships_fct_enrolments_location_id__"),
    ("fct_enrolment_retention", "term_id", "dup", "unique_combination_fct_enrolment_retention"),
    ("fct_enrolment_retention", "children_enrolled", "null", "not_null_fct_enrolment_retention_children_enrolled"),
    ("fct_guard_coverage_daily", "pool_id", "dup", "unique_combination_fct_guard_coverage_daily"),
    ("fct_guard_coverage_daily", "hours_required", "null", "not_null_fct_guard_coverage_daily_hours_required"),
    ("fct_guard_coverage_daily", "location_id", "value", "relationships_fct_guard_coverage_daily_location_id__"),
    ("fct_instructor_coverage_daily", "location_id", "dup", "unique_combination_fct_instructor_coverage_daily"),
    ("fct_instructor_coverage_daily", "sessions_scheduled", "null", "not_null_fct_instructor_coverage_daily_sessions_scheduled"),
    ("fct_certifications", "certification_id", "dup", "unique_fct_certifications_certification_id"),
    ("fct_certifications", "certification_id", "null", "not_null_fct_certifications_certification_id"),
    ("fct_certifications", "days_to_expiry", "null", "not_null_fct_certifications_days_to_expiry"),
    ("fct_certifications", "cert_status", "value", "accepted_values_fct_certifications_cert_status__"),
    ("fct_revenue_monthly", "month_start", "dup", "unique_combination_fct_revenue_monthly"),
    ("fct_revenue_monthly", "invoiced_cents", "null", "not_null_fct_revenue_monthly_invoiced_cents"),
    ("fct_revenue_monthly", "line", "value", "accepted_values_fct_revenue_monthly_line__"),
    ("fct_service_visits", "visit_id", "dup", "unique_fct_service_visits_visit_id"),
    ("fct_service_visits", "visit_id", "null", "not_null_fct_service_visits_visit_id"),
    ("fct_service_visits", "technician_staff_id", "null", "not_null_fct_service_visits_technician_staff_id"),
    ("fct_technician_monthly", "month_start", "dup", "unique_combination_fct_technician_monthly"),
    ("fct_technician_monthly", "visits", "null", "not_null_fct_technician_monthly_visits"),
]
KIND_WORDS = {"dup": "a row twice", "null": "empty", "value": "a made up value"}
def first_where(t: str, cond: str) -> str:
    return f"(select min({PRIMARY_KEY[t]}) from {RAW}.{t} where {cond})"

EDITS = [
    M("a mart loses its company_id", ["assert_every_mart_has_company_id"], edit=("models/marts/dim_location.sql", "select company_id, location_id, location_name, city, state\n", "select location_id, location_name, city, state\n")),
    M("a mart gains a name column", ["assert_no_mart_names_a_child"], edit=("models/marts/dim_location.sql", "select company_id, location_id, location_name, city, state\n", "select company_id, location_id, location_name, city, state, location_name as first_name\n")),
    M("void invoices counted as revenue", ["assert_revenue_matches_invoices"], edit=("models/marts/fct_revenue_monthly.sql", "sum(case when invoice_status <> 'void' then amount_cents else 0 end) as invoiced_cents", "sum(amount_cents) as invoiced_cents")),
    M("hours gap off by one", ["assert_guard_coverage_adds_up"], edit=("models/marts/fct_guard_coverage_daily.sql", "hours_required - hours_worked as hours_gap", "hours_required - hours_worked - 1 as hours_gap")),
    M("expiry window one day wider", ["assert_certification_status_follows_the_days_left"], edit=("models/marts/fct_certifications.sql", "when days_to_expiry <= 30 then", "when days_to_expiry <= 31 then")),
    M("a certification with no days left counted as expired", ["assert_certification_status_follows_the_days_left"], edit=("models/marts/fct_certifications.sql", "when days_to_expiry < 0 then", "when days_to_expiry <= 0 then")),
    M("expired one day late", ["assert_certification_status_follows_the_days_left"], edit=("models/marts/fct_certifications.sql", "when days_to_expiry < 0 then", "when days_to_expiry < -1 then")),
    M("the 90 day window one day wider", ["assert_certification_status_follows_the_days_left"], edit=("models/marts/fct_certifications.sql", "when days_to_expiry <= 90 then", "when days_to_expiry <= 91 then")),    M("retention counted twice", ["assert_retention_is_a_share_of_the_children_enrolled"], edit=("models/marts/fct_enrolment_retention.sql", "'e.children_enrolled') }} end as retention_rate", "'e.children_enrolled') }} * 2 end as retention_rate")),
    M("attendance counted twice", ["assert_attendance_rate_is_a_share"], edit=("models/marts/fct_enrolments.sql", "aq_safe_divide('sessions_present', 'sessions_offered')", "aq_safe_divide('sessions_present * 2', 'sessions_offered')")),
]

RAW_MUTANTS = [
    M("a row with no company", ["assert_every_row_has_a_company"], [f"update {RAW}.shifts set company_id = null where {first('shifts')}"]),
    M("one customer id under two companies", ["assert_ids_never_cross_companies"],
      [f"insert into {RAW}.customers select 'northshore', customer_id, customer_name, customer_type, location_id, created_on from {RAW}.customers where {first('customers')}"]),
    M("a column added to a child record", ["assert_a_child_record_holds_only_the_minimal_fields"], [f"alter table {RAW}.children add column last_name text"]),
    M("a real looking child name", ["assert_names_are_synthetic"], [f"update {RAW}.children set first_name = 'Olivia' where {first('children')}"]),
    M("a staffing invoice a cent off", ["assert_staffing_invoices_match_worked_hours"],
      [f"update {RAW}.invoices set amount_cents = amount_cents + 1 where invoice_id = {first_where('invoices', "line = 'lifeguard_staffing'")}"]),
    M("a pool service invoice a cent off", ["assert_pool_invoices_match_visits"],
      [f"update {RAW}.invoices set amount_cents = amount_cents + 1 where invoice_id = {first_where('invoices', "line = 'pool_service'")}"]),
    M("an enrolment with no invoice", ["assert_one_swim_invoice_per_enrolment"],
      [f"delete from {RAW}.invoices where invoice_id = {first_where('invoices', "line = 'swim_school'")}"]),
    M("a shift after the guard's certification expired", ["assert_no_shift_after_the_lifeguard_certification_expired"],
      [f"update {RAW}.shifts set staff_id = (select staff_id from {RAW}.certifications where cert_type = 'lifeguard' order by expires_on limit 1), shift_date = date '2026-11-30' where {first('shifts')}"]),
    M("a class over capacity", ["assert_no_class_is_over_capacity"],
      [f"update {RAW}.classes set capacity = 1 where class_id = (select class_id from {RAW}.enrolments group by class_id order by count(*) desc, class_id limit 1)"]),
    M("a repeat visit that repeats nothing", ["assert_a_repeat_visit_follows_a_visit_of_the_same_pool"],
      [f"update {RAW}.service_visits set repeat_of_visit_id = null where visit_id = {first_where('service_visits', "visit_type = 'repeat'")}"]),
]


def sql(statements):
    import psycopg2

    conn = psycopg2.connect(PG)
    conn.autocommit = True
    with conn.cursor() as cur:
        for s in statements:
            cur.execute(s)
        out = cur.fetchall() if cur.description else None
    conn.close()
    return out


def fresh_raw_mut():
    sql([f"drop schema if exists {RAW} cascade", f"create schema {RAW}"] + [f"create table {RAW}.{t} as select * from aq_raw.{t}" for t in RAW_TABLES])


def run_dbt(project: Path) -> dict[str, str]:
    """Build the copy into the ae_mut schemas against the mutated raw copy and return {test name: status}."""
    env = dict(os.environ, DBT_USE_COLORS="0")
    subprocess.run([str(DBT), "build", "--target", "mut", "--profiles-dir", str(DBT_DIR), "--project-dir", str(project), "--vars", f"{{aq_raw_schema: {RAW}}}", "--quiet"],
                   cwd=project, env=env, capture_output=True, text=True, timeout=500)
    results = json.loads((project / "target" / "run_results.json").read_text(encoding="utf-8"))["results"]
    return {r["unique_id"].split(".")[2]: r["status"] for r in results if r["unique_id"].startswith("test.")}


def all_test_names() -> list[str]:
    out = subprocess.run([str(DBT), "ls", "--profiles-dir", str(DBT_DIR), "--resource-type", "test", "--output", "name"], cwd=HERE, capture_output=True, text=True,
                         env=dict(os.environ, DBT_USE_COLORS="0")).stdout
    return [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.strip().startswith(("\x1b", "Running", "Registered", "Found")) and " " not in ln.strip() and ":" not in ln]


def copy_project(dest: Path):
    shutil.copytree(HERE, dest, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages", "__pycache__", ".user.yml"))


def claimed(test: str, claims: list[str]) -> bool:
    return any(test.startswith(c) for c in claims)


def mart_edit(model: str, columns: list[tuple[str, str]], col: str, kind: str):
    """The (file, old, new) edit that adds one duplicated or patched row to the end of a mart."""
    if kind == "dup":
        new = "select * from final union all select * from (select * from final limit 1) as d\n"
    else:
        parts = []
        for name, typ in columns:
            if name == col:
                parts.append(f"cast(null as {typ}) as {name}" if kind == "null" else f"cast('NOPE-999' as {typ}) as {name}")
            else:
                parts.append(f"p.{name}")
        new = "select * from final union all select " + ", ".join(parts) + " from (select * from final limit 1) as p\n"
    return (f"models/marts/{model}.sql", "select * from final\n", new)


def mart_columns() -> dict[str, list[tuple[str, str]]]:
    rows = sql([f"select table_name, column_name, data_type from information_schema.columns where table_schema = '{MUT_MARTS}' order by table_name, ordinal_position"])
    out: dict[str, list[tuple[str, str]]] = {}
    for t, c, typ in rows:
        out.setdefault(t, []).append((c, typ))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--part", help="e.g. 1/3: run only that share of the mutants")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--skip-baseline", action="store_true")
    args = ap.parse_args()

    tests = all_test_names()
    work = Path(tempfile.mkdtemp(prefix="aq_mut_"))
    bad = 0
    try:
        fresh_raw_mut()
        base = work / "base"
        copy_project(base)
        status = run_dbt(base)
        red = [t for t, s in status.items() if s != "pass"]
        print(f"BASELINE {'ok' if not red else 'NOT GREEN: ' + ', '.join(red)}: {len(status)} tests run, {len(red)} not passing", flush=True)
        if red:
            return 1
        cols = mart_columns()
        mutants = staging_mutants() + RAW_MUTANTS + EDITS
        for model, col, kind, test in MART_PATCHES:
            mutants.append(M(f"{model}.{col}: {KIND_WORDS[kind]}", [test], edit=mart_edit(model, cols[model], col, kind)))
        unclaimed = [t for t in tests if not any(claimed(t, m["claims"]) for m in mutants)]
        if args.list:
            for m in mutants:
                print(f"{m['name']}: {', '.join(m['claims'])}")
            print(f"{len(tests)} tests, {len(mutants)} mutants, tests with no mutant: {unclaimed or 'none'}")
            return 1 if unclaimed else 0
        if args.part:
            i, n = (int(x) for x in args.part.split("/"))
            mutants = mutants[(i - 1) * len(mutants) // n: i * len(mutants) // n]
        for k, m in enumerate(mutants, 1):
            fresh_raw_mut()
            proj = work / f"m{k}"
            copy_project(proj)
            if m["edit"]:
                f, old, new = m["edit"]
                path = proj / f
                text = path.read_text(encoding="utf-8")
                if text.count(old) != 1:
                    print(f"BROKEN MUTANT {m['name']}: the text to replace appears {text.count(old)} times in {f}")
                    bad += 1
                    continue
                path.write_text(text.replace(old, new, 1), encoding="utf-8")
            sql(m["raw"])
            status = run_dbt(proj)
            red = sorted(t for t, s in status.items() if s in ("fail", "error"))
            caught = [t for t in status if claimed(t, m["claims"]) and status[t] in ("fail", "error")]
            ok = bool(caught) and len(caught) >= sum(1 for t in tests if claimed(t, m["claims"]))
            bad += not ok
            print(f"{'CAUGHT' if ok else 'MISSED'} {m['name']}: wanted {m['claims']}; red: {len(red)} test(s)" + (f" ({', '.join(red[:3])}{' ...' if len(red) > 3 else ''})" if red else ""), flush=True)
        if unclaimed:
            print("TESTS WITH NO MUTANT:", ", ".join(unclaimed))
        print(f"{len(mutants) - bad} of {len(mutants)} mutants caught; {len(tests)} tests in the project, {len(unclaimed)} without a mutant")
        return 1 if (bad or unclaimed) else 0
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            sql([f"drop schema if exists {RAW} cascade", "drop schema if exists ae_mut_aqua cascade", "drop schema if exists ae_mut_aqua_stg cascade"])
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())



