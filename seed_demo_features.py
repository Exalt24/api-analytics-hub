#!/usr/bin/env python
# LIFESPAN: permanent (the demo's Operations page: without it a visitor sees five empty sections)
"""INVENTED records for the Operations page of the demo tenant: shipments, receipts, disputes, an ad plan and Page comments.

The receipt problems come from the same `reconcile` check the reader uses and the ad plan from the same `build_plan` the automation uses, so what the page
shows is what the code decides about these figures. Every insert skips a row that is already there, so running it twice changes nothing.

    python seed_demo.py --features-only    add these to a database that was already seeded
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.orchestration.meta_ad_rank import AdDay, Policy, build_plan
from app.orchestration.textract import reconcile

#: (order, tracking number, status, carrier status, days since shipped, value)
#: Digits, as Meta's ids are: a press on the sample campaign then says Meta is not connected, not that there is no such campaign.
DEMO_CAMPAIGN = "120200000000000001"

SHIPMENTS = (
    ("1001", "DEMO-TRACK-0001", "delivered", "Delivered", 9, "84.00"),
    ("1002", "DEMO-TRACK-0002", "tracking", "InTransit", 3, "126.50"),
    ("1003", "DEMO-TRACK-0003", "problem", "DeliveryFailure", 6, "42.00"),
    ("1004", "DEMO-TRACK-0004", "needs_fix", None, 2, "58.25"),
)
#: (file name, figures the reader returned as (amount, confidence))
RECEIPTS = (
    ("packaging-supplier.pdf", {"SUBTOTAL": ("240.00", 99.1), "TAX": ("19.20", 98.7), "TOTAL": ("259.20", 99.4)}),
    ("courier-invoice.pdf", {"SUBTOTAL": ("118.00", 98.9), "DISCOUNT": ("11.80", 97.5), "SAVINGS": ("11.80", 96.0), "TOTAL": ("106.20", 99.0)}),
    ("office-supplies.jpg", {"SUBTOTAL": ("63.40", 97.8), "TAX": ("5.07", 71.0), "TOTAL": ("68.47", 98.2)}),
)
#: (number, type, status, reason, amount in cents, order, days until evidence is due)
DISPUTES = (
    ("9001", "CHARGEBACK", "NEEDS_RESPONSE", "PRODUCT_NOT_RECEIVED", 8400, "1001", 2),
    ("9002", "INQUIRY", "NEEDS_RESPONSE", "FRAUDULENT", 12650, "1002", 9),
    ("9003", "CHARGEBACK", "UNDER_REVIEW", "PRODUCT_UNACCEPTABLE", 4200, "1003", -3),
    ("9004", "CHARGEBACK", "WON", "DUPLICATE", 5825, "1004", -20),
)
#: (comment, message, why it is queued, suggested action, suggested reply)
COMMENTS = (
    ("demo-c1", "How much is shipping to Cebu?", "a question about shipping", "reply", "Thanks for asking. Shipping is shown at checkout once the address is in."),
    ("demo-c2", "Win a free phone, click my profile", "looks like spam", "hide", None),
    ("demo-c3", "My parcel says delivered but nothing arrived.", "a complaint that needs a person", "reply", "Sorry about that. Send us the order number in a message and we will check it."),
)


def ad_days(until: date) -> list[AdDay]:
    """Four invented ads over a week: a winner, a loser, one with no sales and one too new to judge. Money is in cents."""
    shapes = (("ad-winner", 1800, 4, 6200, 900), ("ad-weak", 1500, 1, 900, 700), ("ad-no-sales", 1400, 0, 0, 650), ("ad-new", 250, 0, 0, 120))
    out = []
    for ad_id, spend, purchases, value, impressions in shapes:
        for back in range(7):
            out.append(AdDay(ad_id=ad_id, adset_id="set-" + ad_id, campaign_id=DEMO_CAMPAIGN, day=until - timedelta(days=back),
                             spend=spend, impressions=impressions, purchases=purchases, value=value, currency="USD"))
    return out


async def seed_features(conn, tenant_id: str, connection_id: str, today: date) -> dict[str, int]:
    """Add the invented records. `conn` already carries the tenant setting."""
    now = datetime.now(timezone.utc)
    for order, number, status, carrier_status, days, value in SHIPMENTS:
        delivered = now - timedelta(days=days - 4) if status == "delivered" else None
        await conn.execute(
            "insert into shipment (tenant_id, order_id, tracking_number, email, value, currency, shipped_at, status, tracking_status, delivered_at, note) "
            "values ($1::uuid, $2, $3, $4, $5, 'USD', $6, $7, $8, $9, $10) on conflict (tenant_id, order_id) do nothing",
            tenant_id, order, number, "buyer-%s@example.com" % order, Decimal(value), (today - timedelta(days=days)).isoformat(), status, carrier_status, delivered,
            "The tracking number was not recognised by the carrier." if status == "needs_fix" else None)

    for name, figures in RECEIPTS:
        fields = {kind: (Decimal(amount), confidence) for kind, (amount, confidence) in figures.items()}
        problems = reconcile(fields)
        kept = {kind: {"amount": str(amount), "confidence": round(confidence, 1)} for kind, (amount, confidence) in fields.items()}
        await conn.execute(
            "insert into receipt (tenant_id, sha256, name, source, fields, problems, status) values ($1::uuid, $2, $3, 'upload', $4::jsonb, $5::jsonb, $6) "
            "on conflict (tenant_id, sha256) do nothing",
            tenant_id, hashlib.sha256(name.encode()).hexdigest(), name, json.dumps(kept), json.dumps(problems), "needs_review" if problems else "ok")

    for number, kind, status, reason, amount, order, due_in in DISPUTES:
        await conn.execute(
            "insert into shopify_dispute (connection_id, dispute_id, tenant_id, order_id, type, status, amount, currency, initiated_at, evidence_due_by, reason) "
            "values ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, 'USD', $8, $9, $10) on conflict (connection_id, dispute_id) do nothing",
            connection_id, "gid://shopify/ShopifyPaymentsDispute/" + number, tenant_id, "gid://shopify/Order/" + order, kind, status, amount,
            (now - timedelta(days=12)).isoformat(), (now + timedelta(days=due_in)).isoformat(), reason)
    await conn.execute(
        "insert into shopify_dispute_read (connection_id, tenant_id, read_at, tried_at) values ($1::uuid, $2::uuid, now(), now() + interval '10 years') "
        "on conflict (connection_id) do nothing", connection_id, tenant_id)  # a far tried_at: the clock never calls the invented store

    if not await conn.fetchval("select count(*) from ad_plan"):
        until = today - timedelta(days=1)
        policy = Policy(min_spend=5000, dead_spend=3000, budget_ceiling=5000)
        plan = build_plan(ad_days(until), policy, until, adset_budgets={"set-ad-winner": 2000, "set-ad-weak": 1500, "set-ad-no-sales": 1500, "set-ad-new": 500},
                          ad_status={ad: "ACTIVE" for ad in ("ad-winner", "ad-weak", "ad-no-sales", "ad-new")})
        stats = [{**dataclasses.asdict(s), "first_day": s.first_day.isoformat(), "roas_bp": s.roas_bp} for s in plan.stats]
        await conn.execute(
            "insert into ad_plan (tenant_id, since, day, currency, policy, stats, actions, notes, campaigns, trigger) "
            "values ($1::uuid, $2, $3, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8::jsonb, $9::jsonb, 'person')",
            tenant_id, until - timedelta(days=6), until, plan.currency, json.dumps(dataclasses.asdict(policy)), json.dumps(stats),
            json.dumps([dataclasses.asdict(a) for a in plan.actions]), json.dumps(plan.notes),
            json.dumps([{"id": DEMO_CAMPAIGN, "name": "Sample campaign", "status": "ACTIVE", "effective_status": "ACTIVE", "spend_cap": None}]))

    for comment_id, message, why, action, reply in COMMENTS:
        await conn.execute(
            "insert into page_comment (tenant_id, comment_id, post_id, message, reason, suggested, suggested_reply) values ($1::uuid, $2, 'demo-post', $3, $4, $5, $6) "
            "on conflict (tenant_id, comment_id) do nothing", tenant_id, comment_id, message, why, action, reply)

    return {name: await conn.fetchval("select count(*) from " + name) for name in ("shipment", "receipt", "shopify_dispute", "ad_plan", "page_comment")}
