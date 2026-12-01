"""POST /api/billing/webhooks/stripe over HTTP (httpx on the ASGI app) against real Postgres: the answers Stripe's retry logic reads.

200 for an event applied, repeated, ignored or held; 400 for one that is not authentic, stale or malformed, with a body that never says which check failed; 503 for an event nobody of ours owns yet (Stripe
sends it again) and for a hub with no signing secret. Refunds, disputes and a cancellation go through the route and leave the wallet, the dispute row and the subscription where the receiver tests say.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from billing_fixtures import SECRETS, counts, needs_db, new_tenants, reset_billing_schema, topup_via_provider, with_rig  # noqa: E402

pytestmark = needs_db

from app.api.stripe_webhook import SIGNATURE_HEADER, StripeWebhookRuntime, router  # noqa: E402
from app.billing import subscriptions  # noqa: E402

NOW = int(time.time())


class World:
    pass


@pytest.fixture()
def world():
    reset_billing_schema()
    w = World()
    w.a, w.b = new_tenants("tenant-a", "tenant-b")
    return w


def make_app(rig, *, configured: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.stripe_webhooks = StripeWebhookRuntime(rig.db, rig.router if configured else None, SECRETS if configured else ())
    return app


async def post(app, event, rig, *, header=None, body=None, timestamp=None):
    raw, signed = rig.events.signed(event, timestamp=timestamp)
    headers = {SIGNATURE_HEADER: signed if header is None else header} if header != "" else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        return await http.post("/api/billing/webhooks/stripe", content=raw if body is None else body, headers=headers)


def test_a_signed_refund_dispute_and_cancellation_are_applied_through_the_route_and_a_repeat_is_answered_200_and_writes_nothing(world):
    async def go(rig):
        pi = (await topup_via_provider(rig, world.a, 3000, "pay-http"))[0].provider_payment_id
        start = datetime.now(timezone.utc) - timedelta(days=10)
        async with rig.db.tenant(world.a) as conn:
            await subscriptions.start_subscription(conn, world.a, plan_code="starter", provider_customer_id="cus_a", provider_subscription_id="sub_a",
                                                   period_start=start, period_end=start + timedelta(days=30))
        app = make_app(rig)
        refund = rig.events.charge_refunded(pi, 3000, 500, "aud")
        dispute = rig.events.dispute("charge.dispute.created", pi, 1000)
        cancel = rig.events.subscription("customer.subscription.deleted", "sub_a", "cus_a", "canceled")
        first = [await post(app, e, rig) for e in (refund, dispute, cancel)]
        again = await post(app, dispute, rig)
        async with rig.db.tenant(world.a) as conn:
            sub = await conn.fetchval("select status from billing_subscription")
            held = await conn.fetchval("select held_minor from billing_dispute")
            audit = await conn.fetchval("select count(*) from billing_webhook_audit")
        return first, again, await counts(rig.db, world.a), sub, held, audit
    first, again, c, sub, held, audit = with_rig(go)
    assert [r.status_code for r in first] == [200, 200, 200] and [r.json()["status"] for r in first] == ["processed"] * 3
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert c["spendable"] == 3000 - 500 - 1000 and sub == "canceled" and held == 1000 and audit == 4


def test_a_forged_stale_or_unsigned_post_is_a_400_with_a_body_that_names_no_check_and_writes_nothing(world):
    async def go(rig):
        pi = (await topup_via_provider(rig, world.a, 2000, "pay-forged-http"))[0].provider_payment_id
        app = make_app(rig)
        event = rig.events.dispute("charge.dispute.created", pi, 500)
        before = await counts(rig.db, world.a)
        forged = await post(app, event, rig, header="t=%d,v1=%s" % (NOW, "0" * 64))
        stale = await post(app, event, rig, timestamp=NOW - 3600)
        unsigned = await post(app, event, rig, header="")
        garbage = await post(app, event, rig, body=b"not json")
        return [forged, stale, unsigned, garbage], before, await counts(rig.db, world.a)
    answers, before, after = with_rig(go)
    assert [r.status_code for r in answers] == [400] * 4 and all(r.json() == {"error": "invalid webhook"} for r in answers) and after == before


def test_an_event_for_a_payment_nobody_of_ours_owns_is_a_503_so_stripe_sends_it_again_and_an_unconfigured_hub_answers_503_too(world):
    async def go(rig):
        stranger = rig.events.dispute("charge.dispute.created", "pi_nobody_knows", 500)
        unowned = await post(make_app(rig), stranger, rig)
        unconfigured = await post(make_app(rig, configured=False), stranger, rig)
        return unowned, unconfigured, await counts(rig.db, world.a)
    unowned, unconfigured, c = with_rig(go)
    assert unowned.status_code == 503 and unconfigured.status_code == 503 and c["billing_webhook_event"] == 0
