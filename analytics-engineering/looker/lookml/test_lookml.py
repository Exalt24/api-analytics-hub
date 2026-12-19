"""Checks on the LookML files that need no Looker server: they are parsed with the `lkml` library, every field reference is resolved, every column is looked up in the
warehouse, every dimension and measure is turned into SQL and run on Postgres, and net revenue is compared with a hand written query on the mart.

Looker itself is not involved (it needs a licensed instance), so this shows the files parse, join and compute the right figures, not that Looker renders them.

    ../../orchestration/.venv/Scripts/python -m pytest test_lookml.py -q      (needs the warehouse on port 5441 with the marts built)
"""
import os
import re
from pathlib import Path

import lkml
import psycopg2
import pytest

HERE = Path(__file__).resolve().parent
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
MEASURE_TYPES = {"count", "count_distinct", "sum", "average", "min", "max", "number"}
DIMENSION_TYPES = {"string", "number", "yesno", "date", "time", "tier", "zipcode", "location"}
REF = re.compile(r"\$\{([A-Za-z0-9_.]+)\}")
TIMEFRAME_SUFFIXES = ("raw", "date", "week", "month", "quarter", "year")


def load():
    model = lkml.load((HERE / "analytics_marts.model.lkml").read_text(encoding="utf-8"))
    views = {}
    for f in sorted((HERE / "views").glob("*.view.lkml")):
        for v in lkml.load(f.read_text(encoding="utf-8"))["views"]:
            views[v["name"]] = v
    return model, views


@pytest.fixture(scope="module")
def conn():
    c = psycopg2.connect(PG)
    c.autocommit = True
    yield c
    c.close()


def fields_of(view):
    """name -> (kind, definition) for every field a ${} reference can name, timeframes of a dimension group included."""
    out = {}
    for d in view.get("dimensions", []):
        out[d["name"]] = ("dimension", d)
    for g in view.get("dimension_groups", []):
        for tf in g.get("timeframes", []):
            out[f"{g['name']}_{tf}"] = ("group", g)
    for m in view.get("measures", []):
        out[m["name"]] = ("measure", m)
    return out


def test_every_view_file_parses_and_the_model_includes_them():
    model, views = load()
    assert set(views) == {"orders", "dim_product", "dim_date", "fct_ad_spend_daily"}
    assert model["includes"] == ["/views/*.view.lkml"]
    assert {e["name"] for e in model["explores"]} == {"orders", "ad_spend"}


def test_every_field_type_is_one_looker_knows():
    _, views = load()
    for v in views.values():
        for d in v.get("dimensions", []):
            assert d.get("type", "string") in DIMENSION_TYPES, (v["name"], d["name"])
        for m in v.get("measures", []):
            assert m["type"] in MEASURE_TYPES, (v["name"], m["name"])


def test_each_view_has_exactly_one_primary_key():
    _, views = load()
    for v in views.values():
        keys = [d["name"] for d in v["dimensions"] if d.get("primary_key") == "yes"]
        assert len(keys) == 1, (v["name"], keys)


def test_every_reference_inside_a_view_resolves_to_a_field_of_that_view():
    _, views = load()
    for v in views.values():
        known = fields_of(v)
        for kind in ("dimensions", "measures", "dimension_groups"):
            for f in v.get(kind, []):
                for ref in REF.findall(f.get("sql", "")):
                    if ref == "TABLE":
                        continue
                    name = ref.split(".")[-1]
                    assert name in known, f"{v['name']}.{f['name']} uses ${{{ref}}}, which the view does not define"


def test_every_explore_join_names_a_real_view_and_real_fields():
    model, views = load()
    for e in model["explores"]:
        base = e.get("from", e["name"])
        assert base in views, e["name"]
        alias = {e["name"]: base}
        for j in e.get("joins", []):
            assert j["name"] in views, f"join {j['name']} has no view"
            assert j.get("relationship") in {"many_to_one", "one_to_many", "one_to_one", "many_to_many"}
            alias[j["name"]] = j.get("from", j["name"])
        for j in e.get("joins", []):
            for ref in REF.findall(j["sql_on"]):
                view_alias, field = ref.split(".")
                assert view_alias in alias, f"{e['name']}: {ref} names a view that is not in the explore"
                assert field in fields_of(views[alias[view_alias]]), f"{e['name']}: {ref} is not a field of {alias[view_alias]}"


def test_every_table_and_column_exists_in_the_warehouse(conn):
    _, views = load()
    with conn.cursor() as cur:
        for v in views.values():
            schema, table = v["sql_table_name"].split(".")
            cur.execute("select column_name from information_schema.columns where table_schema=%s and table_name=%s", (schema, table))
            cols = {r[0] for r in cur.fetchall()}
            assert cols, f"{v['sql_table_name']} is not in the warehouse"
            for kind in ("dimensions", "dimension_groups", "measures"):
                for f in v.get(kind, []):
                    for col in re.findall(r"\$\{TABLE\}\.([a-z_0-9]+)", f.get("sql", "")):
                        assert col in cols, f"{v['name']}.{f['name']} reads {table}.{col}, which does not exist"


def expand(view, name, aggregate):
    """SQL for one field of a view: ${TABLE} becomes the table, a dimension reference becomes that dimension's SQL, a measure reference becomes its aggregate."""
    fields = fields_of(view)
    kind, d = fields[name]
    table = view["sql_table_name"]
    sql = d["sql"].rstrip().rstrip(";").strip() if "sql" in d else ""
    sql = sql.replace("${TABLE}", table)
    sql = REF.sub(lambda m: "(" + expand(view, m.group(1).split(".")[-1], True) + ")", sql)
    if kind == "measure" and aggregate:
        t = d["type"]
        if t == "count":
            return "count(*)"
        if t == "count_distinct":
            flt = d.get("filters", [])
            if flt:
                filtered_field = next(iter(flt[0]))  # a yesno dimension filtered on "yes"
                return f"count(distinct case when {expand(view, filtered_field, False)} then {sql} end)"
            return f"count(distinct {sql})"
        if t == "number":
            return sql
        return f"{t}({sql})"
    if kind == "group":
        return fields_of(view)[name][1]["sql"].replace("${TABLE}", table).rstrip().rstrip(";").strip()
    return sql


def test_every_dimension_and_measure_runs_as_sql(conn):
    _, views = load()
    with conn.cursor() as cur:
        for v in views.values():
            table = v["sql_table_name"]
            for name, (kind, d) in fields_of(v).items():
                if kind == "measure":
                    sql = f"select {expand(v, name, True)} from {table}"
                else:
                    sql = f"select {expand(v, name, False)} from {table} limit 1"
                cur.execute(sql)
                cur.fetchall()


def test_net_revenue_in_lookml_equals_the_mart_total_and_the_hand_written_query(conn):
    _, views = load()
    with conn.cursor() as cur:
        cur.execute(f"select {expand(views['orders'], 'net_revenue', True)} from analytics.fct_orders")
        looker = cur.fetchone()[0]
        cur.execute("select sum(line_net_cents) / 100.0 from analytics.fct_orders")
        hand = cur.fetchone()[0]
        assert looker == hand and looker > 0
        cur.execute(f"select {expand(views['orders'], 'new_customers', True)} from analytics.fct_orders")
        new_customers = cur.fetchone()[0]
        cur.execute("select count(distinct customer_id) from analytics.fct_orders where is_first_order_for_customer")
        assert new_customers == cur.fetchone()[0] > 0
