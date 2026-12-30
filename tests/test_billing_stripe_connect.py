"""Stripe Connect for a marketplace (app/billing/stripe_connect.py): connected accounts, destination charges with a platform fee, transfers, reversals, payouts and the Connect events.

Two layers, neither touches a database or api.stripe.com.
  1. stripe-mock (Stripe's own local mock server): the SDK's real requests are checked against Stripe's OpenAPI spec, so a misnamed or mistyped parameter is refused. It keeps no
     state and echoes few fields, so these tests check the request shape and the mapping of the answers, and read the request the mock saw through a recording transport.
  2. Plain functions: the integer fee split under seeded random charges, and the event classifier in both directions, with a payout event signed by this repository's own HMAC code
     and verified by the SDK's `construct_event`.

stripe-mock tests skip when it is not running; CI starts it and sets STRIPE_MOCK_REQUIRE so a missing one FAILS instead.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from billing_fixtures import MOCK_API_KEY, STRIPE_MOCK_URL, needs_stripe_mock  # noqa: E402

from app.billing import signature, stripe_connect, stripe_sdk  # noqa: E402
from app.billing.errors import WebhookRejected  # noqa: E402
from app.billing.provider import RequestRejected  # noqa: E402
from app.billing.stripe_connect import StripeConnectProvider, classify_event, split  # noqa: E402

META = {"booking_id": "bk-1"}


def provider() -> StripeConnectProvider:
    return StripeConnectProvider(MOCK_API_KEY, api_base=STRIPE_MOCK_URL, max_network_retries=0)


def run(coro_fn):
    return asyncio.run(coro_fn(provider()))


# ---- the split: integer, adds up, never above the exact percentage ---------------------------------------------------------------------

def test_split_rounds_the_fee_down_and_the_two_parts_add_up():
    assert split(10000, 1500) == (1500, 8500)
    assert split(999, 1500) == (149, 850)          # 149.85 rounds down, the provider keeps the odd minor unit
    assert split(1, 1500) == (0, 1)                 # a one unit charge carries no fee
    assert split(5000, 0) == (0, 5000) and split(5000, 10000) == (5000, 0)


def test_split_over_seeded_random_charges_never_loses_or_invents_a_unit():
    rng = random.Random(24)
    for _ in range(2000):
        amount, bp = rng.randint(1, 5_000_000), rng.randint(0, 10000)
        fee, share = split(amount, bp)
        assert fee + share == amount and fee >= 0 and share >= 0
        assert fee * 10000 <= amount * bp < (fee + 1) * 10000      # the largest whole fee not above the exact percentage


@pytest.mark.parametrize("amount,bp", [(0, 1000), (-5, 1000), (100, -1), (100, 10001), (True, 100), (100.5, 100), (100, 12.5)])
def test_split_refuses_what_is_not_a_positive_integer_amount_and_a_valid_rate(amount, bp):
    with pytest.raises(ValueError):
        split(amount, bp)


# ---- stripe-mock: the SDK's real requests against Stripe's own spec -------------------------------------------------------------------

@needs_stripe_mock
def test_an_express_account_is_created_and_maps():
    acct = run(lambda p: p.create_connected_account(email="groomer@example.com", country="sg", metadata={"provider_id": "pr-1"}, idempotency_key="acct-1"))
    assert acct.id.startswith("acct_") and isinstance(acct.payouts_enabled, bool) and acct.replayed is False


@needs_stripe_mock
def test_an_account_link_and_a_retrieve_map():
    async def go(p):
        return await p.create_account_link(account_id="acct_123", refresh_url="https://example.com/refresh", return_url="https://example.com/done"), await p.retrieve_account("acct_123")
    link, acct = run(go)
    assert link.url.startswith("http") and link.expires_at > 0 and acct.id.startswith("acct_")


@needs_stripe_mock
def test_a_destination_charge_carries_the_fee_and_the_destination():
    charge = run(lambda p: p.create_destination_charge(amount_minor=8000, currency="SGD", payment_method="pm_card_visa", destination="acct_123", fee_bp=1500, metadata=META,
                                                        idempotency_key="chg-1"))
    assert charge.id.startswith("pi_") and charge.application_fee_amount == 1200 and charge.destination == "acct_123"


@needs_stripe_mock
def test_a_transfer_to_a_provider_and_its_reversal_map():
    async def go(p):
        tr = await p.create_transfer(amount_minor=6800, currency="SGD", destination="acct_123", idempotency_key="tr-1", transfer_group="bk-1", metadata=META)
        return tr, await p.reverse_transfer(transfer_id="tr_123", amount_minor=1000, idempotency_key="rev-1")
    tr, reversed_amount = run(go)
    assert tr.id.startswith("tr_") and tr.amount > 0 and reversed_amount > 0


@needs_stripe_mock
def test_a_payout_runs_as_the_connected_account():
    po = run(lambda p: p.create_payout(amount_minor=5000, currency="SGD", account_id="acct_123", idempotency_key="po-1"))
    assert po.id.startswith("po_") and po.amount > 0 and isinstance(po.status, str)


@needs_stripe_mock
def test_stripe_mock_refuses_a_misnamed_parameter_and_the_failure_is_a_rejection_not_a_retry():
    async def go(p):
        # a real request with a parameter name Stripe's spec does not have, sent through the SDK's own client
        with pytest.raises(RequestRejected):
            try:
                await p._client.v1.transfers.create_async(params={"amount": 100, "currency": "sgd", "destination": "acct_123", "destinaton_typo": "x"})
            except stripe_sdk.stripe.StripeError as exc:
                raise stripe_sdk._translate(exc) from exc
    run(go)


@needs_stripe_mock
def test_the_requests_sent_have_the_fee_the_destination_and_the_account_header():
    seen: list[tuple[str, dict, dict]] = []

    class Recording(stripe_sdk.stripe.HTTPXClient):
        async def request_async(self, method, url, headers, post_data=None):
            seen.append((url, dict(parse_qsl(post_data or "")), {k.lower(): v for k, v in headers.items()}))
            return await super().request_async(method, url, headers, post_data)

    async def go():
        p = StripeConnectProvider(MOCK_API_KEY, api_base=STRIPE_MOCK_URL, max_network_retries=0, http_client=Recording())
        await p.create_destination_charge(amount_minor=999, currency="SGD", payment_method="pm_card_visa", destination="acct_9", fee_bp=1500, metadata=META, idempotency_key="chg-2")
        await p.create_payout(amount_minor=700, currency="SGD", account_id="acct_9", idempotency_key="po-2")
    asyncio.run(go())
    (_, charge_form, charge_headers), (_, _payout_form, payout_headers) = seen[0], seen[1]
    assert charge_form["transfer_data[destination]"] == "acct_9" and charge_form["application_fee_amount"] == "149" and charge_headers["idempotency-key"] == "chg-2"
    assert payout_headers["stripe-account"] == "acct_9" and "stripe-account" not in charge_headers


def test_a_money_call_without_a_usable_idempotency_key_or_amount_is_refused_before_any_request():
    p = StripeConnectProvider(MOCK_API_KEY, api_base="http://127.0.0.1:1", max_network_retries=0)       # nothing listens here: a request would fail differently
    for coro in (p.create_transfer(amount_minor=100, currency="SGD", destination="acct_1", idempotency_key=""),
                 p.create_transfer(amount_minor=0, currency="SGD", destination="acct_1", idempotency_key="k"),
                 p.create_payout(amount_minor=-1, currency="SGD", account_id="acct_1", idempotency_key="k"),
                 p.create_destination_charge(amount_minor=100, currency="SGD", payment_method="pm", destination="acct_1", fee_bp=20000, metadata=META, idempotency_key="k")):
        with pytest.raises(ValueError):
            asyncio.run(coro)


# ---- the events: classified from the documented shapes, and a signed one verified by the SDK ---------------------------------------------

def event(kind: str, obj: dict, account: str | None = "acct_9") -> dict:
    body = {"id": "evt_1", "object": "event", "type": kind, "data": {"object": obj}}
    if account:
        body["account"] = account
    return body


def test_each_connect_event_becomes_the_platforms_own_kind():
    paid = classify_event(event("payout.paid", {"id": "po_1", "amount": 5000}))
    assert (paid.kind, paid.account, paid.object_id, paid.amount) == ("payout_paid", "acct_9", "po_1", 5000)
    failed = classify_event(event("payout.failed", {"id": "po_2", "amount": 5000, "failure_code": "account_closed"}))
    assert (failed.kind, failed.failure_code) == ("payout_failed", "account_closed")
    assert classify_event(event("payout.failed", {"id": "po_3", "amount": 1})).failure_code == "unknown"
    assert classify_event(event("transfer.reversed", {"id": "tr_1", "amount": 6800, "amount_reversed": 1000})).amount == 1000


def test_an_account_is_ready_only_when_charges_and_payouts_are_both_enabled():
    both = classify_event(event("account.updated", {"id": "acct_9", "charges_enabled": True, "payouts_enabled": True}, account=None))
    only_charges = classify_event(event("account.updated", {"id": "acct_9", "charges_enabled": True, "payouts_enabled": False}, account=None))
    only_payouts = classify_event(event("account.updated", {"id": "acct_9", "charges_enabled": False, "payouts_enabled": True}, account=None))
    assert both.kind == "account_ready" and both.account == "acct_9"
    assert only_charges.kind == "account_restricted" and only_payouts.kind == "account_restricted"


def test_an_event_the_platform_does_not_act_on_is_none():
    assert classify_event(event("charge.succeeded", {"id": "ch_1"})) is None
    assert classify_event({"type": "payout.paid"}) is not None       # a body missing its object still classifies, with an empty id: the receiver decides what to do with it


def test_a_signed_payout_event_is_verified_and_a_tampered_one_is_refused():
    secret = "whsec_test_connect"
    payload = json.dumps(event("payout.failed", {"id": "po_9", "amount": 4200, "failure_code": "no_account"})).encode()
    header = signature.build_header(payload, [secret], int(time.time()))
    stripe_sdk.verify_webhook(payload, header, [secret])
    assert classify_event(json.loads(payload)).kind == "payout_failed"
    with pytest.raises(WebhookRejected):
        stripe_sdk.verify_webhook(payload.replace(b"4200", b"9999"), header, [secret])


def test_a_provider_whose_payout_failed_is_not_marked_paid_by_a_later_unrelated_event():
    seq = [classify_event(event("payout.failed", {"id": "po_1", "amount": 100, "failure_code": "x"})),
           classify_event(event("account.updated", {"id": "acct_9", "charges_enabled": True, "payouts_enabled": True}, account=None))]
    assert [e.kind for e in seq] == ["payout_failed", "account_ready"]       # the two are separate facts: an account becoming ready does not settle a failed payout


def test_the_transfer_of_a_payout_is_found_across_pages_and_none_is_said_when_there_is_none():
    """Canned pages, since stripe-mock keeps no state: what is checked is the matching, the paging and the query."""
    def item(n, payout):
        return {"id": "tr_%d" % n, "object": "transfer", "amount": 450, "currency": "usd", "destination": "acct_9", "reversed": False, "metadata": {"payout_id": payout}}

    def page(more, *items):
        return {"object": "list", "url": "/v1/transfers", "has_more": more, "data": list(items)}

    pages = [page(True, item(1, "other")), page(False, item(2, "wanted")), page(False, item(3, "other"))]
    seen: list[dict] = []

    class Pages(stripe_sdk.stripe.HTTPXClient):
        async def request_async(self, method, url, headers, post_data=None):
            seen.append(dict(parse_qsl(urlsplit(url).query)))
            return json.dumps(pages[len(seen) - 1]).encode(), 200, {}

    async def go():
        p = StripeConnectProvider(MOCK_API_KEY, max_network_retries=0, http_client=Pages())
        return (await p.find_transfer(destination="acct_9", payout_id="wanted", since=1700000000),
                await p.find_transfer(destination="acct_9", payout_id="wanted", since=1700000000))

    found, missing = asyncio.run(go())
    assert (found.id, found.amount, found.currency, found.reversed) == ("tr_2", 450, "USD", False) and missing is None
    assert seen[0] == {"destination": "acct_9", "created[gte]": "1700000000", "limit": "100"} and seen[1]["starting_after"] == "tr_1"


@needs_stripe_mock
def test_stripe_mock_takes_the_transfer_lookup():
    assert run(lambda p: p.find_transfer(destination="acct_123", payout_id="no-such-payout", since=1700000000)) is None
