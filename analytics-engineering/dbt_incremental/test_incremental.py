"""Proof that the incremental model does what it says, against the throwaway Postgres warehouse (the one the README's dbt commands start on port 5441, loaded with
data/load_warehouse.py). Run it with the dbt virtualenv's python:

    analytics-engineering/dbt/.venv/Scripts/python.exe -m pytest analytics-engineering/dbt_incremental/test_incremental.py -q

What it checks, in order: a first build holds every raw order; then three things arrive in the raw table (a brand new order, an existing order whose status changed, and an
order placed long ago that landed late) and an INCREMENTAL run adds the new two and replaces the changed one without a duplicate; the result is identical to a
`--full-refresh` rebuild from everything; and a second incremental run changes nothing. The raw table is put back at the end. The test skips when the warehouse is not running.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg2
import pytest

HERE = Path(__file__).resolve().parent
DBT_DIR = HERE.parent / "dbt"
DBT = DBT_DIR / ".venv" / "Scripts" / "dbt.exe"
DSN = dict(host=os.environ.get("AE_PG_HOST", "127.0.0.1"), port=int(os.environ.get("AE_PG_PORT", "5441")), user="ae", password=os.environ.get("AE_PG_PASSWORD", "ae"),
           dbname="warehouse")
TABLE = "analytics_incr.fct_orders_incremental"


def connect():
    try:
        return psycopg2.connect(connect_timeout=3, **DSN)
    except psycopg2.OperationalError:
        if os.environ.get("AE_WAREHOUSE_REQUIRE") == "1":
            raise
        pytest.skip("the dbt warehouse is not running on port 5441 (see analytics-engineering/README.md)")


def dbt(*args: str) -> None:
    r = subprocess.run([str(DBT), *args, "--project-dir", str(HERE), "--profiles-dir", str(DBT_DIR)], capture_output=True, text=True, cwd=str(HERE))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-500:]


def rows(cur):
    cur.execute("select order_id, customer_id, placed_at, currency, financial_status, channel, _loaded_at from %s order by order_id" % TABLE)
    return cur.fetchall()


def test_incremental_adds_new_rows_replaces_changed_ones_matches_a_full_refresh_and_is_idempotent():
    conn = connect()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("select order_id, financial_status, _loaded_at from raw.orders where order_id = 'O000001'")
    original = cur.fetchone()
    try:
        dbt("run", "--full-refresh")
        base = rows(cur)
        cur.execute("select count(*) from raw.orders")
        assert len(base) == cur.fetchone()[0]

        cur.execute("update raw.orders set financial_status = 'refunded', _loaded_at = (select max(_loaded_at) from raw.orders) + interval '1 hour' where order_id = 'O000001'")
        cur.execute("insert into raw.orders values ('O900001', 'C000001', timestamp '2026-11-02 01:10:00', 'USD', 'paid', 'organic', (select max(_loaded_at) from raw.orders) + interval '1 hour')")
        cur.execute("insert into raw.orders values ('O900002', 'C000002', timestamp '2026-05-01 09:00:00', 'USD', 'paid', 'email', (select max(_loaded_at) from raw.orders) + interval '65 minutes')")

        dbt("run")
        after = rows(cur)
        ids = [r[0] for r in after]
        assert len(after) == len(base) + 2 and len(set(ids)) == len(ids), "a changed order must replace its row, never sit beside it"
        assert [r[4] for r in after if r[0] == "O000001"] == ["refunded"]
        assert "O900001" in ids and "O900002" in ids

        dbt("run")
        assert rows(cur) == after, "a second incremental run with nothing new must change nothing"

        dbt("run", "--full-refresh")
        assert rows(cur) == after, "the incremental table must equal a rebuild from every raw row"
    finally:
        cur.execute("delete from raw.orders where order_id in ('O900001', 'O900002')")
        cur.execute("update raw.orders set financial_status = %s, _loaded_at = %s where order_id = 'O000001'", (original[1], original[2]))
        cur.close()
        conn.close()
