"""Paying a sales rep the commission they earned: the portal routes over real Postgres, the money moved through the official Stripe SDK against stripe-mock."""
from __future__ import annotations

import sys
import uuid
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
from app.billing.stripe_connect import StripeConnectProvider, Transfer  # noqa: E402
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

    async def find_transfer(self, **_):
        return None

    async def create_transfer(self, **_):
        raise self.error


class Forgetful:
    """A Stripe past the day it remembers an idempotency key: every create moves money again, so only looking first stops a second payment."""

    def __init__(self):
        self.made: list[tuple[str, str, Transfer]] = []  # destination, payout id, transfer
        self.lose_answer = False
        self.lookup_error = None

    async def find_transfer(self, *, destination, payout_id, since):
        if self.lookup_error:
            raise self.lookup_error
        return next((t for d, p, t in self.made if d == destination and p == payout_id), None)

    async def create_transfer(self, *, amount_minor, currency, destination, idempotency_key, metadata, **_):
        sent = Transfer("tr_%d" % (len(self.made) + 1), amount_minor, currency, destination, False)
        self.made.append((destination, metadata["payout_id"], sent))
        if self.lose_answer:
            raise OutcomeUnknown("no answer")
        return sent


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


async def ready_to_pay(world, rig, http, app):
    """rep1 is owed 450 and has an account; Stripe is the forgetful stand-in."""
    await earn(world, rig, http)
    await http.post("/api/portal/commissions/payout-accounts", json=account_body(world), headers=auth(world, "admin"))
    app.state.portal.connect = stripe = Forgetful()
    return world.a.users["rep1"], stripe


async def settle(world, http, payout_id, who="admin"):
    return await http.post("/api/portal/commissions/payouts/%s/settle" % payout_id, headers=auth(world, who))


async def listing(world, http, who="admin"):
    return (await http.get("/api/portal/commissions/payouts", headers=auth(world, who))).json()


def test_a_payout_with_no_answer_is_listed_as_unsettled_and_settled_by_its_id(world):
    async def go(rig, http, app):
        rep, stripe = await ready_to_pay(world, rig, http, app)
        stripe.lose_answer = True
        lost = (await open_and_pay(world, http)).json()
        assert lost["status"] == "unknown" and lost["needs_settling"] is True
        owed_row = (await listing(world, http))["owed"][0]
        assert (owed_row["owed_minor"], owed_row["unsettled_minor"]) == (0, 450)

        assert (await settle(world, http, lost["id"], "rep1")).status_code == 403
        assert (await settle(world, http, uuid.uuid4())).status_code == 404
        stripe.lookup_error = OutcomeUnknown("no answer")
        still = (await settle(world, http, lost["id"])).json()
        assert still["status"] == "unknown" and len(stripe.made) == 1, "nothing is sent while Stripe cannot say what it already did"
        stripe.lookup_error = RequestRejected(403, "invalid_request_error", "forbidden", "this key may not list transfers")
        assert (await settle(world, http, lost["id"])).json()["status"] == "unknown"

        stripe.lookup_error, stripe.lose_answer = None, False
        done = (await settle(world, http, lost["id"])).json()
        assert (done["status"], done["transfer_id"], done["needs_settling"]) == ("paid", "tr_1", False) and len(stripe.made) == 1
        assert (await settle(world, http, lost["id"])).json()["replayed"] is True
        assert (await listing(world, http))["owed"][0]["unsettled_minor"] == 0 and await owed(world, http) == {rep: 0}
    with_reps(go)


def test_the_same_request_again_looks_for_the_transfer_before_it_sends(world):
    async def go(rig, http, app):
        _, stripe = await ready_to_pay(world, rig, http, app)
        stripe.lose_answer = True
        await open_and_pay(world, http)
        stripe.lose_answer = False
        again = (await open_and_pay(world, http)).json()
        assert again["status"] == "paid" and len(stripe.made) == 1
    with_reps(go)


def test_settling_sends_what_never_left_and_owes_again_what_came_back(world):
    async def go(rig, http, app):
        rep, stripe = await ready_to_pay(world, rig, http, app)
        app.state.portal.connect = Refusing(OutcomeUnknown("no answer"))
        lost = (await open_and_pay(world, http)).json()
        with psycopg.connect(DSN, autocommit=True) as conn:  # the server stopped between writing it down and hearing back
            conn.execute("update commission_payout set status = 'sending' where id = %s", (lost["id"],))
        assert (await listing(world, http))["payouts"][0]["needs_settling"] is True
        # a key Stripe is still working on says nothing about the money, so the payout is not called failed
        app.state.portal.connect = Refusing(RequestRejected(409, "idempotency_error", "idempotency_key_in_use", "a request with this key is in progress"))
        busy = (await settle(world, http, lost["id"])).json()
        assert busy["status"] == "unknown" and await owed(world, http) == {rep: 0}
        app.state.portal.connect = stripe
        done = (await settle(world, http, lost["id"])).json()
        assert done["status"] == "paid" and len(stripe.made) == 1

        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("update commission_payout set status = 'unknown' where id = %s", (lost["id"],))
        destination, payout_id, sent = stripe.made[0]
        stripe.made[0] = (destination, payout_id, Transfer(sent.id, sent.amount, sent.currency, sent.destination, True))
        back = (await settle(world, http, lost["id"])).json()
        assert back["status"] == "failed" and "reversed" in back["problem"] and await owed(world, http) == {rep: 450}
    with_reps(go)
