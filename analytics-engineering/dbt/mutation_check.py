#!/usr/bin/env python
"""Break every dbt test one at a time and demand that THAT test goes red.

A test that cannot fail is decoration. For each of the project's tests there is a mutant: either a change to a COPY of the raw tables
(a duplicated row, a null, a value outside the allowed list, an orphan key, a price off by a cent) or an edit to a COPY of the dbt project
(a window frame shifted, a column replaced with a constant, a join made to repeat rows). The mutant is built into the `ae_mut` schema with
`dbt build --target mut`, which never touches the real marts, and the test named for it must come back failed. The working tree is not edited.

    python analytics-engineering/dbt/mutation_check.py            # all mutants, about 6 minutes
    python analytics-engineering/dbt/mutation_check.py --part 1/2 # half of them, for the 10 minute foreground limit
    python analytics-engineering/dbt/mutation_check.py --list     # the mutants and the tests each one is meant to turn red

Exit 1 if the unmutated copy is not green, if a test has no mutant, or if a mutant leaves its test green.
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
DBT = HERE / ".venv" / ("Scripts/dbt.exe" if os.name == "nt" else "bin/dbt")
PG = os.environ.get("AE_PG_DSN", "postgresql://ae:ae@127.0.0.1:5441/warehouse")
RAW_TABLES = ["metric_snapshot", "metric", "platform_connection", "sync_run", "orders", "order_lines", "refunds", "products", "customers", "ads_campaign_daily"]

SNAP = "observed_on = '2026-05-01' and metric_key = 'orders'"
ORDER = "order_id = 'O000001'"
LINE = "order_line_id = 'L000001'"
REFUND = "refund_id = 'R00001'"
PRODUCT = "product_id = 'P001'"
CUSTOMER = "customer_id = 'C000001'"
AD = "campaign_id = 'cmp_brand' and report_date = '2026-05-01'"


def dup(t, pred):
    return [f"insert into raw_mut.{t} select * from raw_mut.{t} where {pred} limit 1"]


def nul(t, col, pred):
    return [f"update raw_mut.{t} set {col} = null where {pred}"]


def setv(t, col, val, pred):
    return [f"update raw_mut.{t} set {col} = {val} where {pred}"]


def M(name, claims, raw=None, edit=None):
    return {"name": name, "claims": claims, "raw": raw or [], "edit": edit}


MUTANTS = [
    # ---- staging: the raw table is damaged
    M("snapshot row with no connection", ["not_null_stg_hub__daily_figures_connection_id"], nul("metric_snapshot", "connection_id", SNAP)),
    M("snapshot row for an unknown connection", ["relationships_stg_hub__daily_figures_connection_id"], setv("metric_snapshot", "connection_id", "'no-such-connection'", SNAP)),
    M("snapshot row with no metric", ["not_null_stg_hub__daily_figures_metric_key"], nul("metric_snapshot", "metric_key", SNAP)),
    M("snapshot row with an unknown metric", ["accepted_values_stg_hub__daily_figures_metric_key"], setv("metric_snapshot", "metric_key", "'bogus_metric'", SNAP)),
    M("snapshot row with no day", ["not_null_stg_hub__daily_figures_observed_on"], nul("metric_snapshot", "observed_on", SNAP)),
    M("snapshot row with no value", ["not_null_stg_hub__daily_figures_value_numeric"], nul("metric_snapshot", "value_numeric", SNAP)),
    M("snapshot row twice", ["analytics_hub_unique_combination_stg_hub__daily_figures"], dup("metric_snapshot", SNAP)),
    M("order with no id", ["not_null_stg_shop__orders_order_id"], nul("orders", "order_id", ORDER)),
    M("order twice", ["unique_stg_shop__orders_order_id"], dup("orders", ORDER)),
    M("order with no customer", ["not_null_stg_shop__orders_customer_id"], nul("orders", "customer_id", ORDER)),
    M("order for an unknown customer", ["relationships_stg_shop__orders_customer_id"], setv("orders", "customer_id", "'C999999'", ORDER)),
    M("order with an unknown status", ["accepted_values_stg_shop__orders_financial_status"], setv("orders", "financial_status", "'voided'", ORDER)),
    M("order from an unknown channel", ["accepted_values_stg_shop__orders_channel"], setv("orders", "channel", "'carrier_pigeon'", ORDER)),
    M("order line with no id", ["not_null_stg_shop__order_lines_order_line_id"], nul("order_lines", "order_line_id", LINE)),
    M("order line twice", ["unique_stg_shop__order_lines_order_line_id"], dup("order_lines", LINE)),
    M("order line with no order", ["not_null_stg_shop__order_lines_order_id"], nul("order_lines", "order_id", LINE)),
    M("order line on an unknown order", ["relationships_stg_shop__order_lines_order_id"], setv("order_lines", "order_id", "'O999999'", LINE)),
    M("order line with no product", ["not_null_stg_shop__order_lines_product_id"], nul("order_lines", "product_id", LINE)),
    M("order line for an unknown product", ["relationships_stg_shop__order_lines_product_id"], setv("order_lines", "product_id", "'P999'", LINE)),
    M("order line with no quantity", ["not_null_stg_shop__order_lines_quantity"], nul("order_lines", "quantity", LINE)),
    M("refund with no id", ["not_null_stg_shop__refunds_refund_id"], nul("refunds", "refund_id", REFUND)),
    M("refund twice", ["unique_stg_shop__refunds_refund_id"], dup("refunds", REFUND)),
    M("refund with no order", ["not_null_stg_shop__refunds_order_id"], nul("refunds", "order_id", REFUND)),
    M("refund on an unknown order", ["relationships_stg_shop__refunds_order_id"], setv("refunds", "order_id", "'O999999'", REFUND)),
    M("refund with an unknown reason", ["accepted_values_stg_shop__refunds_reason"], setv("refunds", "reason", "'felt_like_it'", REFUND)),
    M("product with no id", ["not_null_stg_shop__products_product_id"], nul("products", "product_id", PRODUCT)),
    M("product twice", ["unique_stg_shop__products_product_id"], dup("products", PRODUCT)),
    M("product in an unknown category", ["accepted_values_stg_shop__products_category"], setv("products", "category", "'weapons'", PRODUCT)),
    M("customer with no id", ["not_null_stg_shop__customers_customer_id"], nul("customers", "customer_id", CUSTOMER)),
    M("customer twice", ["unique_stg_shop__customers_customer_id"], dup("customers", CUSTOMER)),
    M("customer from an unknown channel", ["accepted_values_stg_shop__customers_acquisition_channel"], setv("customers", "acquisition_channel", "'sandwich_board'", CUSTOMER)),
    M("campaign day twice", ["analytics_hub_unique_combination_stg_ads__campaign_daily"], dup("ads_campaign_daily", AD)),
    M("campaign row with no campaign", ["not_null_stg_ads__campaign_daily_campaign_id"], nul("ads_campaign_daily", "campaign_id", AD)),
    M("campaign row with no spend", ["not_null_stg_ads__campaign_daily_spend_cents"], nul("ads_campaign_daily", "spend_cents", AD)),
    # ---- marts: the model is edited
    M("date spine repeats every day", ["unique_dim_date_date_day"], edit=("models/marts/dim_date.sql", "from spine\n", "from (select date_day from spine union all select date_day from spine) as spine\n")),
    M("date spine gains an empty day", ["not_null_dim_date_date_day"], edit=("models/marts/dim_date.sql", "from spine\n", "from (select date_day from spine union all select cast(null as date)) as spine\n")),
    M("month start is empty", ["not_null_dim_date_month_start"], edit=("models/marts/dim_date.sql", "cast({{ dbt.date_trunc('month', 'date_day') }} as date) as month_start", "cast(null as date) as month_start")),
    M("weekday number runs to 8", ["accepted_values_dim_date_iso_weekday"], edit=("models/marts/dim_date.sql", "{{ ae_iso_weekday('date_day') }} as iso_weekday", "{{ ae_iso_weekday('date_day') }} + 1 as iso_weekday")),
    M("product table repeats a product", ["unique_dim_product_product_id"], edit=("models/marts/dim_product.sql", "left join sold as s", "left join (select * from sold union all select * from sold) as s")),
    M("product id is empty", ["not_null_dim_product_product_id"], edit=("models/marts/dim_product.sql", "    p.product_id,\n    p.product_name", "    cast(null as {{ dbt.type_string() }}) as product_id,\n    p.product_name")),
    M("product category is made up", ["accepted_values_dim_product_category"], edit=("models/marts/dim_product.sql", "    p.category,\n", "    'weapons' as category,\n")),
    M("price band gains a value", ["accepted_values_dim_product_price_band"], edit=("models/marts/dim_product.sql", "else 'high' end", "else 'premium' end")),
    M("order line repeated", ["unique_fct_orders_order_line_id"], edit=("models/marts/fct_orders.sql", "from allocated as a\n", "from (select * from allocated union all select * from allocated) as a\n")),
    M("order line id empty", ["not_null_fct_orders_order_line_id"], edit=("models/marts/fct_orders.sql", "    a.order_line_id,\n", "    cast(null as {{ dbt.type_string() }}) as order_line_id,\n")),
    M("order id empty", ["not_null_fct_orders_order_id"], edit=("models/marts/fct_orders.sql", "select\n    a.order_line_id,\n    a.order_id,", "select\n    a.order_line_id,\n    cast(null as {{ dbt.type_string() }}) as order_id,")),
    M("customer id empty", ["not_null_fct_orders_customer_id"], edit=("models/marts/fct_orders.sql", "    a.customer_id,\n    a.product_id,", "    cast(null as {{ dbt.type_string() }}) as customer_id,\n    a.product_id,")),
    M("product id empty on the fact", ["not_null_fct_orders_product_id"], edit=("models/marts/fct_orders.sql", "    a.product_id,\n    a.order_date,", "    cast(null as {{ dbt.type_string() }}) as product_id,\n    a.order_date,")),
    M("product id points at a missing product", ["relationships_fct_orders_product_id"], edit=("models/marts/fct_orders.sql", "    a.product_id,\n    a.order_date,", "    'P999' as product_id,\n    a.order_date,")),
    M("order day empty", ["not_null_fct_orders_order_date"], edit=("models/marts/fct_orders.sql", "    a.order_date,\n    a.placed_at,", "    cast(null as date) as order_date,\n    a.placed_at,")),
    M("order day outside the calendar", ["relationships_fct_orders_order_date"], edit=("models/marts/fct_orders.sql", "    a.order_date,\n    a.placed_at,", "    cast({{ dbt.dateadd('day', 4000, 'a.order_date') }} as date) as order_date,\n    a.placed_at,")),
    M("status made up on the fact", ["accepted_values_fct_orders_financial_status"], edit=("models/marts/fct_orders.sql", "    a.financial_status,\n    a.channel,", "    'voided' as financial_status,\n    a.channel,")),
    M("gross empty", ["not_null_fct_orders_line_gross_cents"], edit=("models/marts/fct_orders.sql", "    a.line_gross_cents,\n    a.allocated_refund_cents,", "    cast(null as {{ dbt.type_bigint() }}) as line_gross_cents,\n    a.allocated_refund_cents,")),
    M("net empty", ["not_null_fct_orders_line_net_cents"], edit=("models/marts/fct_orders.sql", "    a.line_gross_cents - a.allocated_refund_cents as line_net_cents", "    cast(null as {{ dbt.type_bigint() }}) as line_net_cents")),
    M("campaign day repeated", ["analytics_hub_unique_combination_fct_ad_spend_daily"], edit=("models/marts/fct_ad_spend_daily.sql", "from windowed\n", "from (select * from windowed union all select * from windowed) as windowed\n")),
    M("campaign id empty", ["not_null_fct_ad_spend_daily_campaign_id"], edit=("models/marts/fct_ad_spend_daily.sql", "select\n    account_id,\n    campaign_id,", "select\n    account_id,\n    cast(null as {{ dbt.type_string() }}) as campaign_id,")),
    M("day empty on the ad fact", ["not_null_fct_ad_spend_daily_date_day"], edit=("models/marts/fct_ad_spend_daily.sql", "    campaign_name,\n    date_day,\n    currency,\n    is_gap_filled,", "    campaign_name,\n    cast(null as date) as date_day,\n    currency,\n    is_gap_filled,")),
    M("ad day outside the calendar", ["relationships_fct_ad_spend_daily_date_day"], edit=("models/marts/fct_ad_spend_daily.sql", "    campaign_name,\n    date_day,\n    currency,\n    is_gap_filled,", "    campaign_name,\n    cast({{ dbt.dateadd('day', 4000, 'date_day') }} as date) as date_day,\n    currency,\n    is_gap_filled,")),
    M("spend empty", ["not_null_fct_ad_spend_daily_spend_cents"], edit=("models/marts/fct_ad_spend_daily.sql", "    is_gap_filled,\n    spend_cents,\n    impressions,", "    is_gap_filled,\n    cast(null as {{ dbt.type_bigint() }}) as spend_cents,\n    impressions,")),
    M("seven day spend empty", ["not_null_fct_ad_spend_daily_spend_7d_cents"], edit=("models/marts/fct_ad_spend_daily.sql", "    spend_7d_cents,\n    purchase_value_7d_cents,\n    days_in_window,", "    cast(null as {{ dbt.type_bigint() }}) as spend_7d_cents,\n    purchase_value_7d_cents,\n    days_in_window,")),
    # ---- singular tests
    M("one order line a cent dearer", ["assert_daily_sales_match_hub"], setv("order_lines", "unit_price_cents", "unit_price_cents + 1", LINE)),
    M("refund allocation drops a share", ["assert_refunds_fully_allocated"], edit=("models/marts/fct_orders.sql", "(running_gross_cents - line_gross_cents) + order_gross_cents", "(running_gross_cents - line_gross_cents - 1) + order_gross_cents")),
    M("division turns fractional again", ["assert_money_is_whole_cents"], edit=("macros/dialect.sql", "cast(div(({{ a }}), ({{ b }})) as {{ dbt.type_bigint() }})", "(({{ a }}) / ({{ b }}))")),
    M("refund bigger than the order", ["assert_no_negative_net_line"], setv("refunds", "amount_cents", "amount_cents + 100000", REFUND)),
    M("every order counts as a first order", ["assert_one_first_order_per_customer"], edit=("models/marts/fct_orders.sql", "row_number() over (partition by customer_id order by placed_at, order_id) as customer_order_number", "row_number() over (partition by order_id order by placed_at) as customer_order_number")),
    M("one campaign day a cent dearer", ["assert_campaign_spend_matches_hub"], setv("ads_campaign_daily", "spend_cents", "spend_cents + 1", AD)),
    M("rolling window shifted a day", ["assert_rolling_7d_spend_is_seven_days"], edit=("models/marts/fct_ad_spend_daily.sql", "rows between 6 preceding and current row", "rows between 7 preceding and 1 preceding")),
]


def sql(statements):
    import psycopg2

    conn = psycopg2.connect(PG)
    conn.autocommit = True
    with conn.cursor() as cur:
        for s in statements:
            cur.execute(s)
    conn.close()


def fresh_raw_mut():
    sql(["drop schema if exists raw_mut cascade", "create schema raw_mut"] + [f"create table raw_mut.{t} as select * from raw.{t}" for t in RAW_TABLES])


def run_dbt(project: Path) -> dict[str, str]:
    """Build the copy into ae_mut against raw_mut and return {test name: status}."""
    env = dict(os.environ, DBT_USE_COLORS="0")
    subprocess.run([str(DBT), "build", "--target", "mut", "--profiles-dir", str(project), "--project-dir", str(project), "--vars", "{raw_schema: raw_mut}", "--quiet"],
                   cwd=project, env=env, capture_output=True, text=True, timeout=500)
    results = json.loads((project / "target" / "run_results.json").read_text(encoding="utf-8"))["results"]
    return {r["unique_id"].split(".")[2]: r["status"] for r in results if r["unique_id"].startswith("test.")}


def all_test_names() -> list[str]:
    out = subprocess.run([str(DBT), "ls", "--profiles-dir", str(HERE), "--resource-type", "test", "--output", "name"], cwd=HERE, capture_output=True, text=True, env=dict(os.environ, DBT_USE_COLORS="0")).stdout
    return [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.strip().startswith(("\x1b", "Running", "Registered", "Found")) and " " not in ln.strip() and ":" not in ln]


def copy_project(dest: Path):
    shutil.copytree(HERE, dest, ignore=shutil.ignore_patterns(".venv", "target", "logs", "dbt_packages", "__pycache__", ".user.yml"))


def claimed(test: str, claims: list[str]) -> bool:
    return any(test.startswith(c) for c in claims)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--part", help="e.g. 1/2: run only that share of the mutants")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--skip-baseline", action="store_true")
    args = ap.parse_args()

    tests = all_test_names()
    unclaimed = [t for t in tests if not any(claimed(t, m["claims"]) for m in MUTANTS)]
    if args.list:
        for m in MUTANTS:
            print(f"{m['name']}: {', '.join(m['claims'])}")
        print(f"{len(tests)} tests, {len(MUTANTS)} mutants, tests with no mutant: {unclaimed or 'none'}")
        return 1 if unclaimed else 0

    mutants = MUTANTS
    if args.part:
        i, n = (int(x) for x in args.part.split("/"))
        mutants = MUTANTS[(i - 1) * len(MUTANTS) // n: i * len(MUTANTS) // n]

    bad = 0
    work = Path(tempfile.mkdtemp(prefix="ae_mut_"))
    try:
        if not args.skip_baseline and (not args.part or args.part.startswith("1/")):
            fresh_raw_mut()
            base = work / "base"
            copy_project(base)
            status = run_dbt(base)
            red = [t for t, s in status.items() if s != "pass"]
            print(f"BASELINE {'ok' if not red else 'NOT GREEN: ' + ', '.join(red)}: {len(status)} tests run, {len(red)} not passing")
            bad += bool(red)
        for k, m in enumerate(mutants, 1):
            fresh_raw_mut()
            proj = work / f"m{k}"
            copy_project(proj)
            if m["edit"]:
                f, old, new = m["edit"]
                path = proj / f
                text = path.read_text(encoding="utf-8")
                if old not in text:
                    print(f"BROKEN MUTANT {m['name']}: the text to replace is not in {f}")
                    bad += 1
                    continue
                path.write_text(text.replace(old, new, 1), encoding="utf-8")
            sql(m["raw"])
            status = run_dbt(proj)
            red = sorted(t for t, s in status.items() if s in ("fail", "error"))
            caught = [t for t in status if claimed(t, m["claims"]) and status[t] in ("fail", "error")]
            ok = bool(caught) and len(caught) >= sum(1 for t in tests if claimed(t, m["claims"]))
            bad += not ok
            print(f"{'CAUGHT' if ok else 'MISSED'} {m['name']}: wanted {m['claims']}; red: {len(red)} test(s){' (' + ', '.join(red[:4]) + (' ...' if len(red) > 4 else '') + ')' if red else ''}", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        try:
            sql(["drop schema if exists raw_mut cascade", "drop schema if exists ae_mut cascade"])
        except Exception:
            pass
    if unclaimed:
        print("TESTS WITH NO MUTANT:", ", ".join(unclaimed))
    total = len(mutants)
    print(f"{total - bad if not unclaimed else total - bad} of {total} mutants caught; {len(tests)} tests in the project, {len(unclaimed)} without a mutant")
    return 1 if (bad or unclaimed) else 0


if __name__ == "__main__":
    sys.exit(main())
