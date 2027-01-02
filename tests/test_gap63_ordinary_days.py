"""Review round 63: a receipt that prints its discount as a deduction, a report address pasted with a mark nobody can see, a run cut short while
submission is off, and the default ending of the apply workflow."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
psycopg = pytest.importorskip("psycopg")
pytest.importorskip("asyncpg")

from app.api.reports import Schedule  # noqa: E402
from app.billing.payments import said_money  # noqa: E402
from app.db import Database  # noqa: E402
from app.jobs import formfill, hitl  # noqa: E402
from app.orchestration.textract import TextractClient, reconcile  # noqa: E402

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def receipt(discount: str) -> dict:
    figures = {"SUBTOTAL": "80.00", "DISCOUNT": discount, "TAX": "6.00", "TOTAL": "81.00"}
    return {"ExpenseDocuments": [{"SummaryFields": [{"Type": {"Text": k}, "ValueDetection": {"Text": v, "Confidence": 99.0}} for k, v in figures.items()]}]}


@pytest.mark.parametrize("printed", ["5.00", "-5.00", "-$5.00", "5.00-", "(5.00)", "($5.00)", "$5.00-"])
def test_a_discount_is_what_was_taken_off_however_the_receipt_marks_it(printed):
    assert reconcile(TextractClient.summary(receipt(printed))) == []


def test_an_amount_in_a_currency_without_cents_is_not_divided():
    assert (said_money(2000, "USD"), said_money(5, "USD"), said_money(2000, "JPY")) == ("20.00 USD", "0.05 USD", "2000 JPY")


@pytest.mark.parametrize("pasted_as", ["client@example.test\u200b", "\u200eclient@example.test", "cli\u2060ent@example.test "])
def test_a_report_address_is_saved_without_the_marks_that_cannot_be_seen(pasted_as):
    assert Schedule(email=pasted_as).email == "client@example.test"


def sql(query, *args):
    with psycopg.connect(DSN, autocommit=True) as conn:
        cur = conn.execute(query, args)
        return cur.fetchall() if cur.description else []


@pytest.fixture(scope="module")
def schema():
    try:
        conn = psycopg.connect(DSN, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL")
    with conn:
        conn.execute("drop schema if exists public cascade; create schema public")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            conn.execute(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("submit", [False, True])
def test_a_run_a_stopped_server_left_says_whether_anything_can_have_been_sent(schema, submit):
    tenant, url = str(uuid.uuid4()), "https://forms.example.test/%s" % uuid.uuid4().hex
    sql("insert into tenant (id, name, slug) values (%s, 'r63', %s)", tenant, "r63-%s" % tenant[:8])
    run = sql("insert into application_run (tenant_id, apply_url, state, updated_at) values (%s, %s, 'filling', now() - interval '40 minutes') returning id::text", tenant, url)[0][0]

    async def go():
        db = Database(DSN, max_size=2)
        await db.connect()
        try:
            await hitl.give_up_stale(db, tenant, run, submit=submit)
        finally:
            await db.close()

    asyncio.run(go())
    state, detail = sql("select state, detail from application_run where id = %s", run)[0]
    assert state == "failed" and (formfill.MAYBE_SENT in detail) is submit, detail


def test_a_filled_run_ends_the_apply_workflow_well():
    flow = json.loads((ROOT / "n8n" / "job_apply.workflow.json").read_text(encoding="utf-8"))
    def after(name):
        return [[c["node"] for c in branch] for branch in flow["connections"][name]["main"]]
    assert after("Manual review?")[1] == ["Filled only?"]
    assert after("Filled only?") == [["Done: filled"], ["Stop and Error"]] and after("Done: filled") == [["Report the outcome"]]
