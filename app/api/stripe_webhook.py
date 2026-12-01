"""Stripe's webhook endpoint: POST /api/billing/webhooks/stripe.

No credential: the `Stripe-Signature` header over the raw body is the authentication, and billing/webhooks.py has the order of the checks (verify, route by our own rows, write once and apply in
one transaction). The answers are Stripe's contract: 200 for an event that was applied, repeated, ignored or held, 400 for one that is not authentic, stale or malformed (the reason goes to the log,
never into the body), 503 for one nobody of ours owns yet (Stripe sends it again). 503 also when no signing secret is configured here, so a hub without Stripe starts the same.

CONFIGURATION: STRIPE_WEBHOOK_SECRETS, comma separated (two while a secret is being rolled). The routing connection uses the narrow `billing_router` role.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.billing import webhooks
from app.db import Database

router = APIRouter(prefix="/api/billing")
SIGNATURE_HEADER = "Stripe-Signature"


@dataclass
class StripeWebhookRuntime:
    db: Database
    billing_router: Database | None = None
    secrets: tuple[str, ...] = ()


async def build_stripe_webhook_runtime(db: Database) -> StripeWebhookRuntime:
    """From the environment. With no secret the route answers 503 and no second pool is opened."""
    secrets = tuple(s.strip() for s in os.environ.get("STRIPE_WEBHOOK_SECRETS", "").split(",") if s.strip())
    runtime = StripeWebhookRuntime(db, secrets=secrets)
    if secrets:
        runtime.billing_router = Database(role=os.environ.get("BILLING_ROUTER_ROLE", "billing_router"), min_size=1, max_size=2)
        await runtime.billing_router.connect()
    return runtime


async def close_stripe_webhook_runtime(runtime: StripeWebhookRuntime) -> None:
    if runtime.billing_router is not None:
        await runtime.billing_router.close()


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request):
    runtime: StripeWebhookRuntime = request.app.state.stripe_webhooks
    if runtime.billing_router is None or not runtime.secrets:
        raise HTTPException(status_code=503, detail="the Stripe webhook is not configured here")
    code, body = await webhooks.handle_http(runtime.db, runtime.billing_router, await request.body(), request.headers.get(SIGNATURE_HEADER), runtime.secrets)
    return JSONResponse(status_code=code, content=body)
