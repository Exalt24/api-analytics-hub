"""Paying a sales rep the commission they earned: the portal routes over real Postgres, the money moved through the official Stripe SDK against stripe-mock."""
from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from billing_fixtures import DSN, MOCK_API_KEY, SECRETS, STRIPE_MOCK_URL, needs_stripe_mock  # noqa: E402
from portal_fixtures import needs_db, psycopg, reset_world, with_portal  # noqa: E402

pytestmark = [needs_db, needs_stripe_mock]

import asyncpg  # noqa: E402

from app.billing import webhooks  # noqa: E402
from app.billing.provider import OutcomeUnknown, RequestRejected  # noqa: E402
from app.billing.stripe_connect import StripeConnectProvider  # noqa: E402
from test_access_api_db import LINES, _provider_id, auth, idem, make_app  # noqa: E402


@pytest.fixture()
def world():
    class W:
        pass
    w = W()
    w.a, w.b = reset_world("tenant-a", "tenant-b")
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute((ROOT / "migrations" / "054_commission_payouts.sql").read_text(encoding="utf-8"))
    return w


class Refusing:
    """A Stripe that answers every transfer with `error`."""

    def __init__(self, error):
        self.error = error

    async def create_transfer(self, **_):
        raise self.error


def with_reps(fn):
    async def body(rig):
        app = make_app(rig)
        app.state.portal.connect = StripeConnectProvider(MOCK_API_KEY, api_base=STRIPE_MOCK_URL, max_network_retries=0)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            return await fn(rig, http, app)
    return with_portal(body)


async def earn(world, rig, http):
    """c1 pays an invoice of 9000, so rep1 (500 basis points) is owed 450."""
    iid = (await http.post("/api/portal/invoices", json={"clinic_id": world.a.clinics["c1"], "lines": LINES}, headers=idem(world, "admin", "inv-1"))).json()["id"]
    await http.post("/api/portal/invoices/%s/finalize" % iid, headers=auth(world, "admin"))
    topup = await http.post("/api/portal/payments", json={"amount_minor": 12000, "currency": "USD", "payment_method": "pm_fake_ok"}, headers=idem(world, "clinic1", "top-1"))
    body, header = rig.events.signed(rig.events.payment_intent("payment_intent.succeeded", rig.fake.payment_intents[await _provider_id(rig, world, topup.json()["payment_id"])]))
    await webhooks.receive(rig.db, rig.router, body, header, SECRETS, verify=rig.verify)
    paid = await http.post("/api/portal/invoices/%s/pay" % iid, json={"method": "wallet"}, headers=idem(world, "clinic1", "pay-1"))
    assert paid.json()["status"] == "paid", paid.text
    return iid


def account_body(world, label="rep1"):
    return {"rep_user_id": world.a.users[label], "email": "rep@example.com", "country": "us", "return_url": "https://portal.example.com/payouts"}


def payout_body(world, label="rep1"):
    return {"rep_user_id": world.a.users[label], "currency": "usd"}


async def open_and_pay(world, http, key="po-1"):
    return await http.post("/api/portal/commissions/payouts", json=payout_body(world), headers=idem(world, "admin", key))


async def owed(world, http, who="admin"):
    return {r["rep_user_id"]: r["owed_minor"] for r in (await http.get("/api/portal/commissions/payouts", headers=auth(world, who))).json()["owed"]}


def test_an_admin_opens_an_account_and_pays_once_and_a_rep_sees_only_their_own(world):
    async def go(rig, http, app):
        iid = await earn(world, rig, http)
        early = await open_and_pay(world, http, "po-0")
        assert early.status_code == 422 and early.json()["detail"] == "this rep has no payout account yet"
        by_rep = await http.post("/api/portal/commissions/payout-accounts", json=account_body(world), headers=auth(world, "rep1"))
        not_a_rep = await http.post("/api/portal/commissions/payout-accounts", json=account_body(world, "clinic1"), headers=auth(world, "admin"))
        assert by_rep.status_code == 403 and not_a_rep.status_code == 422
        opened = await http.post("/api/portal/commissions/payout-accounts", json=account_body(world), headers=auth(world, "admin"))
        assert opened.status_code == 200, opened.text
        assert opened.json()["onboarding_url"].startswith("http") and opened.json()["account"].startswith("acct_")
        rep = world.a.users["rep1"]
        assert await owed(world, http) == {rep: 450}
        assert (await http.post("/api/portal/commissions/payouts", json=payout_body(world), headers=idem(world, "rep1", "mine"))).status_code == 403
        paid = (await open_and_pay(world, http)).json()
        assert paid["status"] == "paid" and paid["amount_minor"] == 450 and paid["transfer_id"].startswith("tr_"), paid
        again = (await open_and_pay(world, http)).json()
        assert again["replayed"] is True and again["id"] == paid["id"]
        nothing = await open_and_pay(world, http, "po-2")
        assert nothing.status_code == 422 and "nothing is owed" in nothing.json()["detail"]
        mismatched = await http.post("/api/portal/commissions/payouts", json=payout_body(world, "rep2"), headers=idem(world, "admin", "po-1"))
        assert mismatched.status_code == 409
        mine = (await http.get("/api/portal/commissions/payouts", headers=auth(world, "rep1"))).json()
        theirs = (await http.get("/api/portal/commissions/payouts", headers=auth(world, "rep2"))).json()
        assert [p["id"] for p in mine["payouts"]] == [paid["id"]] and theirs == {"owed": [], "payouts": []}
        assert (await http.get("/api/portal/commissions/payouts", headers=auth(world, "clinic1"))).status_code == 403
        # a refund after the money went out leaves the rep owing, so nothing more is sent until new commission covers it
        await http.post("/api/portal/invoices/%s/refund" % iid, json={"amount_minor": 1000}, headers=idem(world, "admin", "rf-1"))
        assert await owed(world, http) == {rep: -50}
        assert (await open_and_pay(world, http, "po-3")).status_code == 422
    with_reps(go)


def test_a_refusal_leaves_the_money_owed_and_no_answer_is_settled_by_the_same_request(world):
    async def go(rig, http, app):
        await earn(world, rig, http)
        await http.post("/api/portal/commissions/payout-accounts", json=account_body(world), headers=auth(world, "admin"))
        rep, real = world.a.users["rep1"], app.state.portal.connect
        app.state.portal.connect = Refusing(RequestRejected(400, "invalid_request_error", "account_invalid", "the account cannot receive transfers yet"))
        refused = (await open_and_pay(world, http, "po-1")).json()
        assert refused["status"] == "failed" and "cannot receive" in refused["problem"] and await owed(world, http) == {rep: 450}
        app.state.portal.connect = Refusing(OutcomeUnknown("no answer"))
        lost = (await open_and_pay(world, http, "po-2")).json()
        assert lost["status"] == "unknown" and await owed(world, http) == {rep: 0}
        assert (await open_and_pay(world, http, "po-3")).status_code == 422  # the unanswered money is not sent a second time
        app.state.portal.connect = real
        settled = (await open_and_pay(world, http, "po-2")).json()
        assert settled["status"] == "paid" and settled["id"] == lost["id"]
        rows = (await http.get("/api/portal/commissions/payouts", headers=auth(world, "admin"))).json()["payouts"]
        assert [r["status"] for r in rows] == ["failed", "paid"]
    with_reps(go)


def test_the_database_itself_refuses_a_payout_written_by_a_rep(world):
    async def go(rig, http, app):
        async with rig.db.session(world.a.tenant, "sales_rep", world.a.users["rep1"]) as conn:
            await conn.execute("insert into commission_payout (tenant_id, rep_user_id, currency, amount_minor, idempotency_key) values ($1::uuid, $2::uuid, 'USD', 100, 'sneaky')",
                               world.a.tenant, world.a.users["rep1"])

    async def attempt(rig, http, app):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await go(rig, http, app)
    with_reps(attempt)
