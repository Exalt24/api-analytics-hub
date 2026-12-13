"""The second company onboarding scenario, end to end, on generated sample data. docs/second-company-onboarding.md has the commands and the measured output.

    python -m pytest analytics-engineering/aquatics/test_second_company.py -q

Needs the warehouse (the throwaway Postgres on port 5441 of analytics-engineering/README.md) and, for the hub part, the hub's Postgres (`docker compose up -d --wait`, port 5433),
and the repo's virtualenv. The warehouse tests skip when it is not running; the hub tests skip when the hub's database is not; AQ_REQUIRE_SERVICES=1 makes either a failure.
It DROPS the aquatics schemas of the warehouse and the `public` schema of the hub database, like the other database suites of this repo.

The order is the scenario: company A (harbor, all three lines) is onboarded alone and measured; company B (northshore, lifeguard staffing only) is onboarded from its JSON file
and nothing else; then A is measured again. What is shown, in the tests below:

  * A's row count and checksum are the same before and after B (raw tables, marts, and the hub's stored snapshots).
  * B had no rows anywhere before, and has its own after.
  * The second onboarding changed no code: a hash over every source file of the scenario is the same before and after.
  * A's reader cannot read B's schema, the shared marts or the raw rows, and the same the other way round; nobody can write through a view.
  * In the hub, A's tenant (as the request role, under row level security) sees none of B's snapshots or connections, and A's encrypted credentials do not open with B's binding.
  * B's invoices synced into the hub add up, month by month, to B's revenue mart.
  * A third company, written to a temporary file, goes through the same code and leaves A alone.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("AQ_REPO_ROOT", HERE.parents[1]))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO))

import generate_aquatics as gen  # noqa: E402
import hub_onboard  # noqa: E402
import onboard  # noqa: E402
import pgdb  # noqa: E402
import tenant_access  # noqa: E402

WAREHOUSE = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
HUB = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")
HUB_MIGRATIONS = ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "006_ga4_metrics.sql", "007_meta_metrics.sql", "013_ads_and_business_metrics.sql")
REQUIRE = os.environ.get("AQ_REQUIRE_SERVICES") == "1"


def reachable(dsn: str) -> bool:
    try:
        pgdb.connect(dsn).close()
        return True
    except Exception:
        return False


HAVE_WAREHOUSE, HAVE_HUB = reachable(WAREHOUSE), reachable(HUB)
if REQUIRE and not (HAVE_WAREHOUSE and HAVE_HUB):
    raise RuntimeError("AQ_REQUIRE_SERVICES is set but the warehouse or the hub database is not reachable")
needs_warehouse = pytest.mark.skipif(not HAVE_WAREHOUSE, reason="the warehouse is not running on port 5441 (analytics-engineering/README.md)")
needs_both = pytest.mark.skipif(not (HAVE_WAREHOUSE and HAVE_HUB), reason="the warehouse (5441) and the hub database (5433) must both run")

HARBOR, NORTHSHORE = gen.COMPANIES / "harbor.json", gen.COMPANIES / "northshore.json"


def sql(dsn: str, query: str, params: tuple = ()):
    conn = pgdb.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(query, params or None)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


def code_hash() -> str:
    """One sha256 over every source file the scenario runs: the aquatics scripts, the dbt project, the hub's app and its migrations. A company file and the manifest are not code."""
    h = hashlib.sha256()
    roots = [HERE, HERE.parent / "dbt_aquatics", REPO / "app", REPO / "migrations"]
    for root in roots:
        for p in sorted(root.rglob("*")):
            parts = set(p.relative_to(root).parts)
            if not p.is_file() or parts & {"__pycache__", "target", "logs", "companies", ".pytest_cache"} or p.name in ("manifest.json",) or p.suffix in (".pyc",) or p.name.startswith("test_"):
                continue
            h.update((root.name + "/" + str(p.relative_to(root)).replace("\\", "/")).encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def reset_warehouse() -> None:
    conn = pgdb.connect(WAREHOUSE)
    try:
        with conn.cursor() as cur:
            cur.execute("select rolname from pg_roles where rolname like 'aq\\_t\\_%'")
            for (role,) in cur.fetchall():
                cur.execute(f"drop owned by {pgdb.quote_ident(role)}")
                cur.execute(f"drop role {pgdb.quote_ident(role)}")
            cur.execute("select nspname from pg_namespace where nspname like 'aq\\_t\\_%' or nspname in ('aq_raw', 'analytics_aqua', 'analytics_aqua_stg')")
            for (s,) in cur.fetchall():
                cur.execute(f"drop schema {pgdb.quote_ident(s)} cascade")
    finally:
        conn.close()


def reset_hub() -> None:
    conn = pgdb.connect(HUB)
    try:
        with conn.cursor() as cur:
            cur.execute("drop schema if exists public cascade")
            cur.execute("create schema public")
            for name in HUB_MIGRATIONS:
                cur.execute((REPO / "migrations" / name).read_text(encoding="utf-8"))
    finally:
        conn.close()


def measure(company: str, hub_tenant) -> dict:
    conn = pgdb.connect(WAREHOUSE)
    try:
        with conn.cursor() as cur:
            fp = tenant_access.company_fingerprint(cur, company)
    finally:
        conn.close()
    return {"raw": fp["raw_total"], "marts": fp["marts_total"], "tables": fp, "hub": hub_onboard.hub_fingerprint(HUB, hub_tenant) if HAVE_HUB else None}


@pytest.fixture(scope="module")
def scenario():
    if not HAVE_WAREHOUSE:
        pytest.skip("the warehouse is not running")
    reset_warehouse()
    if HAVE_HUB:
        reset_hub()
    hub_dsn = HUB if HAVE_HUB else None
    a_cfg, b_cfg = gen.load_config(HARBOR), gen.load_config(NORTHSHORE)
    a_tenant = hub_onboard.tenant_id_for(a_cfg["hub"]["tenant_slug"])
    b_tenant = hub_onboard.tenant_id_for(b_cfg["hub"]["tenant_slug"])

    out: dict = {"a_report": onboard.onboard(HARBOR, WAREHOUSE, hub_dsn=hub_dsn)}
    out["a_before"] = measure("harbor", a_tenant)
    out["b_before"] = measure("northshore", b_tenant)
    out["b_schema_existed_before"] = bool(sql(WAREHOUSE, "select 1 from pg_namespace where nspname = 'aq_t_northshore'"))
    out["code_before"] = code_hash()
    out["b_report"] = onboard.onboard(NORTHSHORE, WAREHOUSE, hub_dsn=hub_dsn)  # the second onboarding: this call and the file are all there is
    out["code_after"] = code_hash()
    out["a_after"] = measure("harbor", a_tenant)
    out["b_after"] = measure("northshore", b_tenant)
    out["a_tenant"], out["b_tenant"] = a_tenant, b_tenant
    return out


# ------------------------------------------------------------------ before and after


@needs_warehouse
def test_company_a_is_onboarded_with_every_check_green_and_rows_of_its_own(scenario):
    r = scenario["a_report"]
    assert r["dbt"].get("fail", 0) == 0 and r["dbt"].get("error", 0) == 0 and r["dbt"]["pass"] >= 121
    assert scenario["a_before"]["raw"][0] > 15000 and scenario["a_before"]["marts"][0] > 5000


@needs_warehouse
def test_company_b_had_no_rows_and_no_schema_before_and_has_its_own_after(scenario):
    assert scenario["b_before"]["raw"][0] == 0 and scenario["b_before"]["marts"][0] == 0
    assert scenario["b_schema_existed_before"] is False
    assert scenario["b_after"]["raw"][0] > 4000 and scenario["b_after"]["marts"][0] > 1000
    assert set(scenario["b_report"]["tenant_schemas"]) == {"harbor", "northshore"}


@needs_warehouse
def test_company_a_has_the_same_row_count_and_checksum_after_company_b_is_onboarded(scenario):
    for part in ("raw", "marts"):
        assert scenario["a_after"][part] == scenario["a_before"][part], part
    assert scenario["a_after"]["tables"] == scenario["a_before"]["tables"], "a table of A changed"


@needs_both
def test_company_a_in_the_hub_is_unchanged_by_company_b(scenario):
    assert scenario["a_before"]["hub"][0] > 1000 and scenario["a_after"]["hub"] == scenario["a_before"]["hub"]
    assert scenario["b_before"]["hub"][0] == 0 and scenario["b_after"]["hub"][0] > 1000
    assert scenario["a_before"]["hub"][1] != scenario["b_after"]["hub"][1]


@needs_warehouse
def test_the_second_onboarding_changed_no_code(scenario):
    assert scenario["code_before"] == scenario["code_after"]


@needs_warehouse
def test_onboarding_a_company_again_changes_nothing(scenario):
    again = onboard.onboard(HARBOR, WAREHOUSE, hub_dsn=HUB if HAVE_HUB else None)
    assert again["fingerprint"]["raw_total"] == scenario["a_before"]["raw"] and again["fingerprint"]["marts_total"] == scenario["a_before"]["marts"]
    if HAVE_HUB:
        assert again["hub"]["fingerprint"] == scenario["a_before"]["hub"]


@needs_warehouse
def test_a_bad_company_file_is_refused_before_anything_is_touched(scenario, tmp_path):
    cfg = json.loads(HARBOR.read_text(encoding="utf-8"))
    cfg.update(company_id="bad; drop schema public", code="BD")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(gen.ConfigError):
        onboard.onboard(bad, WAREHOUSE)
    assert sql(WAREHOUSE, "select count(*) from pg_namespace where nspname like 'aq\\_t\\_bad%'")[0][0] == 0
    assert measure("harbor", scenario["a_tenant"])["raw"] == scenario["a_before"]["raw"]


# ------------------------------------------------------------------ the warehouse boundary


def as_reader(company: str, query: str):
    """Run one query as a company's reader role (SET ROLE from the owner connection, like the hub's own isolation suite does for app_request)."""
    conn = pgdb.connect(WAREHOUSE)
    try:
        with conn.cursor() as cur:
            cur.execute(f"set role {pgdb.quote_ident(tenant_access.names(company)[1])}")
            cur.execute(query)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


PAIRS = [("harbor", "northshore"), ("northshore", "harbor")]
MARTS = ["dim_customer", "dim_location", "fct_certifications", "fct_enrolment_retention", "fct_enrolments", "fct_guard_coverage_daily", "fct_instructor_coverage_daily",
         "fct_revenue_monthly", "fct_service_visits", "fct_technician_monthly"]


@needs_warehouse
@pytest.mark.parametrize("me,other", PAIRS)
def test_a_reader_sees_only_its_own_company_in_every_mart(scenario, me, other):
    for mart in MARTS:
        mine = as_reader(me, f"select count(*), count(distinct company_id), min(company_id) from {tenant_access.names(me)[0]}.{mart}")[0]
        assert mine[1] <= 1 and (mine[0] == 0 or mine[2] == me), mart
        expected = sql(WAREHOUSE, f"select count(*) from analytics_aqua.{mart} where company_id = %s", (me,))[0][0]
        assert mine[0] == expected, mart
        assert as_reader(me, f"select count(*) from {tenant_access.names(me)[0]}.{mart} where company_id = '{other}'")[0][0] == 0, "naming the other company still returns nothing"


@needs_warehouse
@pytest.mark.parametrize("me,other", PAIRS)
def test_a_reader_cannot_open_the_other_companys_schema_the_shared_marts_or_the_raw_rows(scenario, me, other):
    for target in (f"{tenant_access.names(other)[0]}.fct_revenue_monthly", "analytics_aqua.fct_revenue_monthly", "analytics_aqua_stg.stg_aq__invoices", "aq_raw.invoices", "aq_raw.children"):
        with pytest.raises(Exception, match="permission denied"):
            as_reader(me, f"select * from {target}")


@needs_warehouse
@pytest.mark.parametrize("me,other", PAIRS)
def test_a_reader_cannot_write_through_its_views_or_change_the_schema(scenario, me, other):
    schema = tenant_access.names(me)[0]
    for stmt in (f"delete from {schema}.dim_location", f"insert into {schema}.dim_location (company_id) values ('{other}')", f"drop view {schema}.dim_location",
                 f"create table {schema}.x (a int)", f"update {schema}.fct_revenue_monthly set invoiced_cents = 0"):
        with pytest.raises(Exception, match="permission denied|must be owner|cannot (insert|update|delete)"):
            as_reader(me, stmt)


@needs_warehouse
def test_every_mart_is_exposed_to_every_company_and_none_is_left_out(scenario):
    for company in ("harbor", "northshore"):
        views = {r[0] for r in sql(WAREHOUSE, "select table_name from information_schema.tables where table_schema = %s", (tenant_access.names(company)[0],))}
        assert views == set(MARTS)


# ------------------------------------------------------------------ the hub boundary


def as_hub_tenant(tenant, query: str, params: tuple = ()):
    conn = pgdb.connect(HUB)
    try:
        with conn.cursor() as cur:
            cur.execute("set role app_request")
            if tenant is not None:
                cur.execute("select set_config('app.tenant_id', %s, false)", (str(tenant),))
            cur.execute(query, params or None)
            return cur.fetchall()
    finally:
        conn.close()


@needs_both
def test_in_the_hub_tenant_a_cannot_read_tenant_b_under_row_level_security(scenario):
    a, b = scenario["a_tenant"], scenario["b_tenant"]
    mine = as_hub_tenant(a, "select count(*) from metric_snapshot")[0][0]
    assert mine == scenario["a_after"]["hub"][0]
    assert as_hub_tenant(a, "select count(*) from metric_snapshot where tenant_id = %s", (str(b),))[0][0] == 0
    assert as_hub_tenant(a, "select count(*) from platform_connection")[0][0] == 1
    assert as_hub_tenant(a, "select count(*) from sync_run where tenant_id = %s", (str(b),))[0][0] == 0
    assert as_hub_tenant(b, "select count(*) from metric_snapshot")[0][0] == scenario["b_after"]["hub"][0]
    assert as_hub_tenant(b, "select count(*) from metric_snapshot where tenant_id = %s", (str(a),))[0][0] == 0
    assert as_hub_tenant(None, "select count(*) from metric_snapshot")[0][0] == 0, "no tenant set sees nothing"


@needs_both
def test_a_connection_credential_opens_only_with_its_own_tenant_and_connection(scenario):
    from app.crypto import CredentialCipher, DecryptionFailed

    cipher = CredentialCipher()
    (a_blob, a_conn), (b_blob, b_conn) = [as_hub_tenant(t, "select credentials_enc, id from platform_connection")[0] for t in (scenario["a_tenant"], scenario["b_tenant"])]
    assert cipher.decrypt(bytes(a_blob), CredentialCipher.aad(str(scenario["a_tenant"]), str(a_conn), "quickbooks"))
    with pytest.raises(DecryptionFailed):
        cipher.decrypt(bytes(a_blob), CredentialCipher.aad(str(scenario["b_tenant"]), str(b_conn), "quickbooks"))


@needs_both
@pytest.mark.parametrize("company,tenant_key", [("harbor", "a_tenant"), ("northshore", "b_tenant")])
def test_the_invoices_synced_into_the_hub_add_up_month_by_month_to_the_revenue_mart(scenario, company, tenant_key):
    hub = dict(sql(HUB, "select to_char(observed_on, 'YYYY-MM-01'), sum(value_numeric) from metric_snapshot where tenant_id = %s and metric_key = 'invoiced_amount' group by 1",
                   (str(scenario[tenant_key]),)))
    mart = dict(sql(WAREHOUSE, "select to_char(month_start, 'YYYY-MM-01'), sum(invoiced_cents) from analytics_aqua.fct_revenue_monthly where company_id = %s group by 1", (company,)))
    assert {k: int(v) for k, v in hub.items() if v} == {k: int(v) for k, v in mart.items()}
    assert len(mart) >= 11


# ------------------------------------------------------------------ a third company, from a file in a temporary folder


@needs_warehouse
def test_a_third_company_goes_through_the_same_code_and_leaves_the_others_alone(scenario, tmp_path):
    cfg = json.loads(HARBOR.read_text(encoding="utf-8"))
    cfg.update(company_id="lakeside", code="LK", name="Lakeside Pool Care (sample)", seed=7, lines=["pool_service"], scale={"service_customers_per_location": 5, "technicians": 2},
               locations=[{"location_id": "LK-L1", "name": "Lakeside One", "city": "Boise", "state": "ID"}],
               hub={"tenant_slug": "lakeside-pool-care", "connections": [{"platform": "quickbooks", "external_account": "9130350000000103"}]})
    path = tmp_path / "lakeside.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    before_code = code_hash()
    try:
        report = onboard.onboard(path, WAREHOUSE, hub_dsn=HUB if HAVE_HUB else None)
        assert report["fingerprint"]["raw_total"][0] > 100 and "lakeside" in report["tenant_schemas"]
        assert code_hash() == before_code
        for company, key in (("harbor", "a_before"), ("northshore", "b_after")):
            now = measure(company, scenario["a_tenant"])
            assert now["raw"] == scenario[key]["raw"] and now["marts"] == scenario[key]["marts"], company
        assert as_reader("lakeside", "select count(*) from aq_t_lakeside.fct_technician_monthly")[0][0] > 0
        with pytest.raises(Exception, match="permission denied"):
            as_reader("lakeside", "select * from aq_t_harbor.fct_revenue_monthly")
    finally:  # put the warehouse back to two companies
        conn = pgdb.connect(WAREHOUSE)
        try:
            with conn.cursor() as cur:
                cur.execute("drop schema if exists aq_t_lakeside cascade")
                cur.execute("drop owned by aq_t_lakeside_reader")
                cur.execute("drop role if exists aq_t_lakeside_reader")
                from schema import RAW_TABLES

                for t in RAW_TABLES:
                    cur.execute(f"delete from aq_raw.{t} where company_id = 'lakeside'")
        finally:
            conn.close()
        onboard.run_dbt(WAREHOUSE)
        conn = pgdb.connect(WAREHOUSE)
        try:
            with conn.cursor() as cur:
                tenant_access.expose_all(cur)
        finally:
            conn.close()




