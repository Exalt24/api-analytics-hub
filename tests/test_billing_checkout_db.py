"""Stripe Checkout for a wallet top-up: the official SDK opens a hosted Checkout Session against stripe-mock, and the signed `checkout.session.completed` event, delivered to
the real receiver on real Postgres, credits the wallet once.

WHAT IT WAS RUN AGAINST. stripe-mock (Stripe's own local mock server, checked against Stripe's OpenAPI spec; it keeps no state and sends no webhooks) and events built and signed by
this repository's own code (fake_provider.Events), because stripe-mock cannot send one. No Stripe account or key exists for this project, so nothing here reached api.stripe.com.
The stand-in events are written from the saved pages, so the shape of a Checkout event is checked against the same reading of the docs and not against a live one.

Both suites skip when their service is not running; CI starts both and sets STRIPE_MOCK_REQUIRE and BILLING_REQUIRE_DB so a missing one fails instead.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from billing_fixtures import (CURRENCY, MOCK_API_KEY, SECRETS, STRIPE_MOCK_URL, counts, needs_db, needs_stripe_mock, new_tenants, reset_billing_schema,  # noqa: E402
                              with_rig)

pytestmark = [needs_db, needs_stripe_mock]

from app.billing import payments, stripe_sdk, webhooks  # noqa: E402
from app.billing.errors import IdempotencyConflict  # noqa: E402

URLS = {"success_url": "https://app.example.test/billing/done", "cancel_url": "https://app.example.test/billing/cancelled"}


class World:
    pass


@pytest.fixture()
def world():
    reset_billing_schema()
    w = World()
    w.a, w.b = new_tenants("tenant-a", "tenant-b")
    return w


def mock() -> stripe_sdk.StripeSdkProvider:
    return stripe_sdk.StripeSdkProvider(MOCK_API_KEY, api_base=STRIPE_MOCK_URL)


def session_event(rig, payment_id: str, *, amount=2000, payment_status="paid", intent="pi_checkout_1", event_type="checkout.session.completed", **kw):
    obj = {"id": "cs_test_1", "object": "checkout.session", "mode": "payment", "amount_total": amount, "currency": "aud", "payment_status": payment_status,
           "status": "complete", "payment_intent": intent if payment_status == "paid" else None, "client_reference_id": payment_id, "metadata": {"payment_id": payment_id}}
    return rig.events.event(event_type, obj, **kw)


async def deliver(rig, event):
    body, header = rig.events.signed(event)
    return await webhooks.receive(rig.db, rig.router, body, header, SECRETS, verify=rig.verify)


def test_the_sdk_opens_a_checkout_session_on_stripe_mock_and_the_answer_maps_to_ours():
    import asyncio
    session = asyncio.run(mock().create_checkout_session(amount_minor=2000, currency="AUD", product_name="Wallet top-up", metadata={"payment_id": "pay-1"},
                                                         idempotency_key="cs-key-1", **URLS))
    assert session.id.startswith("cs_") and session.status in ("open", "complete", "expired") and session.replayed is False


def test_stripe_mock_refuses_a_checkout_request_with_a_wrongly_typed_amount_and_the_sdk_error_becomes_a_rejection():
    import asyncio

    from app.billing.provider import RequestRejected
    with pytest.raises((RequestRejected, ValueError)):
        asyncio.run(mock().create_checkout_session(amount_minor="lots", currency="AUD", product_name="x", metadata={}, idempotency_key="cs-key-2", **URLS))


def test_a_checkout_is_opened_once_per_key_and_the_wallet_is_credited_only_by_the_signed_paid_event_and_only_once(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-1", **URLS)
        again = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-1", **URLS)
        opened = await counts(rig.db, world.a)
        event = session_event(rig, res.payment_id)
        first = await deliver(rig, event)
        replay = await deliver(rig, event)
        second_object = await deliver(rig, session_event(rig, res.payment_id))
        return res, again, opened, first, replay, second_object, await counts(rig.db, world.a)
    res, again, opened, first, replay, second_object, after = with_rig(go, sdk=True)
    assert res.session_id.startswith("cs_") and res.status == "processing" and again.payment_id == res.payment_id and again.replayed
    assert opened["billing_payment"] == 1 and opened["spendable"] == 0 and opened["billing_transaction"] == 0
    assert first.status == "processed" and replay.status == "duplicate" and second_object.status == "processed"
    assert after["spendable"] == 2000 and after["billing_transaction"] == 1 and after["billing_payment"] == 1


def test_the_later_payment_intent_event_for_the_same_checkout_credits_nothing_more(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-2", **URLS)
        await deliver(rig, session_event(rig, res.payment_id))
        pi = {"id": "pi_checkout_1", "object": "payment_intent", "amount": 2000, "currency": "aud", "status": "succeeded", "metadata": {"payment_id": res.payment_id}}
        later = await deliver(rig, rig.events.payment_intent("payment_intent.succeeded", pi))
        return later, await counts(rig.db, world.a)
    later, after = with_rig(go, sdk=True)
    assert after["spendable"] == 2000 and after["billing_transaction"] == 1 and later.status in ("processed", "ignored")


def test_a_completed_session_that_is_not_paid_yet_credits_nothing_and_the_async_event_credits_it(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-3", **URLS)
        unpaid = await deliver(rig, session_event(rig, res.payment_id, payment_status="unpaid"))
        waiting = await counts(rig.db, world.a)
        paid = await deliver(rig, session_event(rig, res.payment_id, event_type="checkout.session.async_payment_succeeded"))
        return unpaid, waiting, paid, await counts(rig.db, world.a)
    unpaid, waiting, paid, after = with_rig(go, sdk=True)
    assert unpaid.status == "ignored" and waiting["spendable"] == 0 and paid.status == "processed" and after["spendable"] == 2000


def test_a_session_event_for_another_amount_than_we_asked_is_held_and_never_credited(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-4", **URLS)
        got = await deliver(rig, session_event(rig, res.payment_id, amount=9000))
        return got, await counts(rig.db, world.a)
    got, after = with_rig(go, sdk=True)
    assert got.status == "held" and after["spendable"] == 0 and after["billing_transaction"] == 0


def test_a_session_event_that_names_another_tenants_payment_is_refused_and_credits_neither(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-5", **URLS)
        event = session_event(rig, res.payment_id)
        event["data"]["object"]["metadata"]["tenant_id"] = world.b
        try:
            await deliver(rig, event)
            raised = False
        except webhooks.WebhookUnroutable:
            raised = True
        return raised, await counts(rig.db, world.a), await counts(rig.db, world.b)
    raised, a, b = with_rig(go, sdk=True)
    assert raised and a["spendable"] == 0 and b["spendable"] == 0


def test_the_same_key_with_different_content_is_a_conflict_and_opens_no_second_session(world):
    async def go(rig):
        await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-6", **URLS)
        with pytest.raises(IdempotencyConflict):
            await payments.start_checkout(rig.db, mock(), world.a, amount_minor=3000, currency=CURRENCY, key="co-6", **URLS)
        return await counts(rig.db, world.a)
    after = with_rig(go, sdk=True)
    assert after["billing_payment"] == 1


def test_a_tampered_session_event_is_a_400_and_writes_nothing(world):
    async def go(rig):
        res = await payments.start_checkout(rig.db, mock(), world.a, amount_minor=2000, currency=CURRENCY, key="co-7", **URLS)
        body, header = rig.events.signed(session_event(rig, res.payment_id))
        status, _ = await webhooks.handle_http(rig.db, rig.router, body.replace(b'"amount_total": 2000', b'"amount_total": 9999').replace(b'"amount_total":2000', b'"amount_total":9999'),
                                               header, SECRETS, verify=rig.verify)
        return status, await counts(rig.db, world.a)
    status, after = with_rig(go, sdk=True)
    assert status == 400 and after["spendable"] == 0 and after["billing_webhook_event"] == 0
