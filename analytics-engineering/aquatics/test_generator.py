"""The generator and the company file checks, with no database and no network. Every rule here is also a dbt test over the loaded rows (dbt_aquatics/tests); this file is the
fast, offline copy of it, so a change to the generator is caught before anything is loaded.

    python -m pytest analytics-engineering/aquatics/test_generator.py -q

Positive control first: the two real company files build and pass every check. Then each guard is shown to fire on a made up bad input.
"""
from __future__ import annotations

import copy
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import pytest

import generate_aquatics as gen
from schema import PRIMARY_KEY, RAW_TABLES

HERE = Path(__file__).resolve().parent
EXPECTED_CHILD_COLUMNS = ("company_id", "child_id", "first_name", "birth_year", "level", "parent_customer_id")


@pytest.fixture(scope="module")
def worlds():
    out = {}
    for p in gen.all_company_files():
        cfg = gen.load_config(p)
        out[cfg["company_id"]] = (cfg, gen.build(cfg))
    return out


def col(rows, table, name):
    i = [c for c, _ in RAW_TABLES[table]].index(name)
    return [r[i] for r in rows[table]]


def closed(month: str, cfg: dict) -> bool:
    """A month is invoiced once its last day has come: on or before the company's as-of day."""
    return gen._month_end(date.fromisoformat(month + "-01")) <= date.fromisoformat(cfg["as_of"])


def records(rows, table):
    names = [c for c, _ in RAW_TABLES[table]]
    return [dict(zip(names, r)) for r in rows[table]]


# ------------------------------------------------------------------ positive control


def test_there_are_two_companies_and_both_build_with_every_table(worlds):
    assert set(worlds) == {"harbor", "northshore"}
    for _, rows in worlds.values():
        assert set(rows) == set(RAW_TABLES)
        assert all(len(r) == len(RAW_TABLES[t]) for t, rs in rows.items() for r in rs)


def test_two_builds_give_the_same_bytes_and_match_the_manifest():
    first, second = gen.current_manifest(), gen.current_manifest()
    assert first == second
    assert first == json.loads(gen.MANIFEST.read_text(encoding="utf-8")), "the generator changed: run it with --write-manifest if that was meant"


def test_a_different_seed_gives_different_rows(worlds):
    cfg, rows = worlds["harbor"]
    other = gen.build({**cfg, "seed": cfg["seed"] + 1})
    assert gen.fingerprint(other)["shifts"] != gen.fingerprint(rows)["shifts"]
    assert gen.fingerprint(other)["enrolments"] != gen.fingerprint(rows)["enrolments"]


# ------------------------------------------------------------------ the company file


def good() -> dict:
    return copy.deepcopy(json.loads((gen.COMPANIES / "harbor.json").read_text(encoding="utf-8")))


def test_the_good_file_passes():
    assert gen.validate_config(good())["scale"]["class_capacity"] == 6


@pytest.mark.parametrize("change", [
    lambda c: c.update(company_id="Harbor"),
    lambda c: c.update(company_id="x; drop schema public"),
    lambda c: c.update(company_id='a"b'),
    lambda c: c.update(company_id="a" * 40),
    lambda c: c.update(code="h"),
    lambda c: c.update(code="HBXYZ"),
    lambda c: c.update(lines=[]),
    lambda c: c.update(lines=["swim_school", "swim_school"]),
    lambda c: c.update(lines=["bakery"]),
    lambda c: c.update(history_start="2025-12-02"),
    lambda c: c.update(as_of="2026-01-15"),
    lambda c: c.update(locations=[]),
    lambda c: c["locations"][0].update(location_id="XX-L1"),
    lambda c: c["locations"][0].update(location_id=c["locations"][1]["location_id"]),
    lambda c: c["locations"][0].pop("city"),
    lambda c: c["scale"].update(guards_per_location=-1),
    lambda c: c["scale"].update(guards_per_location=2.5),
    lambda c: c["scale"].update(bakers=3),
    lambda c: c["scale"].update(technicians=0),
    lambda c: c.pop("seed"),
])
def test_a_bad_company_file_is_refused_with_a_reason(change):
    cfg = good()
    change(cfg)
    with pytest.raises(gen.ConfigError):
        gen.validate_config(cfg)


# ------------------------------------------------------------------ children, names, ids


def test_a_child_record_holds_only_the_minimal_fields(worlds):
    assert tuple(c for c, _ in RAW_TABLES["children"]) == EXPECTED_CHILD_COLUMNS
    for cfg, rows in worlds.values():
        for r in records(rows, "children"):
            assert tuple(r) == EXPECTED_CHILD_COLUMNS
            assert re.fullmatch(r"Child \d{4}", r["first_name"])
            assert 2 <= date.fromisoformat(cfg["as_of"]).year - r["birth_year"] <= 15, r


def test_every_name_is_plainly_synthetic(worlds):
    for _, rows in worlds.values():
        assert all(re.fullmatch(r"(Family|Facility|Property|Business) \d+", n) for n in col(rows, "customers", "customer_name"))
        assert all(re.fullmatch(r"Staff \d{3}", n) for n in col(rows, "staff", "staff_name"))


def test_ids_carry_the_company_code_are_unique_and_never_shared_between_companies(worlds):
    seen: dict[str, str] = {}
    for company, (cfg, rows) in worlds.items():
        for table, pk in PRIMARY_KEY.items():
            ids = col(rows, table, pk)
            assert len(set(ids)) == len(ids), table
            if table != "companies":
                assert all(i.startswith(cfg["code"] + "-") for i in ids), table
        for i in col(rows, "customers", "customer_id") + col(rows, "pools", "pool_id") + col(rows, "staff", "staff_id") + col(rows, "children", "child_id"):
            assert seen.setdefault(i, company) == company
        assert set(col(rows, "customers", "company_id")) <= {company}


def test_every_foreign_key_points_at_a_row_that_exists(worlds):
    spec = json.loads((HERE / "staging_tests.json").read_text(encoding="utf-8"))
    for _, rows in worlds.values():
        for table, column, parent in spec["fks"]:
            have = set(col(rows, parent, PRIMARY_KEY[parent]))
            missing = [v for v in col(rows, table, column) if v is not None and v not in have]
            assert not missing, (table, column, missing[:3])


# ------------------------------------------------------------------ the second company runs one line only


def test_the_second_company_has_the_staffing_line_and_nothing_of_the_other_two(worlds):
    _, rows = worlds["northshore"]
    for table in ("children", "classes", "class_sessions", "enrolments", "attendance", "waitlist", "service_visits", "chemical_readings"):
        assert rows[table] == [], table
    assert rows["shifts"] and rows["invoices"]
    assert set(col(rows, "invoices", "line")) == {"lifeguard_staffing"}


# ------------------------------------------------------------------ the rules the marts depend on


def test_no_guard_works_a_shift_after_the_lifeguard_certification_expired(worlds):
    for _, rows in worlds.values():
        expires = {r["staff_id"]: r["expires_on"] for r in records(rows, "certifications") if r["cert_type"] == "lifeguard"}
        late = [s["shift_id"] for s in records(rows, "shifts") if s["staff_id"] and s["shift_date"] > expires[s["staff_id"]]]
        assert late == []


def test_no_class_is_over_capacity_and_every_enrolment_has_one_invoice(worlds):
    cfg, rows = worlds["harbor"]
    per_class = Counter(col(rows, "enrolments", "class_id"))
    cap = dict(zip(col(rows, "classes", "class_id"), col(rows, "classes", "capacity")))
    assert all(n <= cap[k] for k, n in per_class.items())
    price = dict(zip(col(rows, "classes", "class_id"), col(rows, "classes", "price_cents")))
    swim = {i["source_ref"]: i["amount_cents"] for i in records(rows, "invoices") if i["line"] == "swim_school"}
    assert {e["enrolment_id"]: price[e["class_id"]] for e in records(rows, "enrolments")} == swim


def test_staffing_invoices_are_hours_worked_times_the_rate(worlds):
    for cfg, rows in worlds.values():
        rate = dict(zip(col(rows, "pools", "pool_id"), col(rows, "pools", "rate_cents")))
        owner = dict(zip(col(rows, "pools", "pool_id"), col(rows, "pools", "customer_id")))
        owed: dict[tuple, int] = defaultdict(int)
        for s in records(rows, "shifts"):
            if s["shift_status"] == "worked":
                owed[(owner[s["pool_id"]], s["shift_date"].strftime("%Y-%m"))] += (s["end_hour"] - s["start_hour"]) * rate[s["pool_id"]]
        billed = {(i["customer_id"], i["source_ref"]): i["amount_cents"] for i in records(rows, "invoices") if i["line"] == "lifeguard_staffing"}
        assert billed == {k: v for k, v in owed.items() if closed(k[1], cfg)}


def test_pool_service_invoices_bill_scheduled_once_emergency_twice_and_repeat_never(worlds):
    cfg, rows = worlds["harbor"]
    rate = dict(zip(col(rows, "pools", "pool_id"), col(rows, "pools", "rate_cents")))
    owed: dict[tuple, int] = defaultdict(int)
    for v in records(rows, "service_visits"):
        owed[(v["customer_id"], v["visit_date"].strftime("%Y-%m"))] += {"scheduled": 1, "emergency": 2, "repeat": 0}[v["visit_type"]] * rate[v["pool_id"]]
    billed = {(i["customer_id"], i["source_ref"]): i["amount_cents"] for i in records(rows, "invoices") if i["line"] == "pool_service"}
    assert billed == {k: v for k, v in owed.items() if closed(k[1], cfg)}


def test_a_repeat_visit_follows_an_earlier_visit_of_the_same_pool(worlds):
    _, rows = worlds["harbor"]
    by_id = {v["visit_id"]: v for v in records(rows, "service_visits")}
    repeats = [v for v in by_id.values() if v["visit_type"] == "repeat"]
    assert repeats
    for v in repeats:
        before = by_id[v["repeat_of_visit_id"]]
        assert before["pool_id"] == v["pool_id"] and before["visit_date"] < v["visit_date"]
    assert all(v["repeat_of_visit_id"] is None for v in by_id.values() if v["visit_type"] != "repeat")


def test_the_sample_holds_what_a_director_would_ask_about(worlds):
    """Each answer has something to find: expired and soon to expire certifications, unfilled and no show shifts, a waitlist, a cross sold customer, a repeat visit."""
    cfg, rows = worlds["harbor"]
    as_of = date.fromisoformat(cfg["as_of"])
    days = [(c["expires_on"] - as_of).days for c in records(rows, "certifications")]
    assert any(d < 0 for d in days) and any(0 <= d <= 30 for d in days)
    assert {"unfilled", "no_show", "worked"} <= set(col(rows, "shifts", "shift_status"))
    assert {"cancelled_no_instructor", "cancelled_weather", "held"} == set(col(rows, "class_sessions", "session_status"))
    assert col(rows, "waitlist", "waitlist_id")
    assert {"cancelled_by_family", "absent", "present", "school_cancelled"} == set(col(rows, "attendance", "attendance_status"))
    parents = set(col(rows, "children", "parent_customer_id"))
    assert parents & set(col(rows, "pools", "customer_id")), "no family also has its pool serviced"
    assert {"scheduled", "repeat", "emergency"} == set(col(rows, "service_visits", "visit_type"))
    assert {"paid", "open", "void"} == set(col(rows, "invoices", "invoice_status"))



def test_the_names_of_a_schema_and_a_role_are_built_only_from_a_valid_company_id():
    import tenant_access

    assert tenant_access.names("harbor") == ("aq_t_harbor", "aq_t_harbor_reader")
    for bad in ("Harbor", "x; drop schema public", 'a"b', "", "9lives", "a" * 40):
        with pytest.raises(ValueError):
            tenant_access.names(bad)


def test_some_certifications_sit_on_each_boundary_of_the_status_rule(worlds):
    """Days left of 30 and 31, 0 and -1, 90 and 91 each occur, in every company that has certifications, so a rule moved by one day changes an answer."""
    for cfg, rows in worlds.values():
        as_of = date.fromisoformat(cfg["as_of"])
        left = {(c["expires_on"] - as_of).days for c in records(rows, "certifications")}
        assert set(gen.BOUNDARY_DAYS) <= left, (cfg["company_id"], sorted(set(gen.BOUNDARY_DAYS) - left))
