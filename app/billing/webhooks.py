"""The webhook receiver: verify a signed provider event, find whose it is, write it once, and apply it in the same transaction as the ledger lines it causes.

THE ORDER OF THE STEPS, and why each is where it is:

  1. VERIFY FIRST (`verify`: signature.verify by default, or stripe_sdk.verify_webhook, which is the SDK's own construct_event). Nothing is read from the body, looked up or written until the Stripe-Signature header checks out over the raw bytes
     and the timestamp is recent. Recording an event id before this would let a forged event poison the dedupe table.
  2. ROUTE. The event arrives before anyone knows whose it is. `find_tenant` asks the narrow `billing_router` role, which can read the payments and the
     subscriptions for their provider ids and nothing else. It routes by OUR rows (the payment's provider id or our payment id, the subscription's provider
     customer or subscription id), never by a tenant id the body names: a body that names another tenant than the one our row belongs to is refused.
     An event with no row to route by (a refund that beat its payment) raises WebhookUnroutable and is answered with a non-2xx, so the provider sends
     it again.
  3. WRITE ONCE. One tenant transaction inserts the event row (`unique (tenant_id, provider_event_id)`), applies the handler and marks the row's final
     status, so the event and its ledger lines commit together or not at all. A second delivery of the same id meets the unique row and writes nothing.
     A handler that raises (a database fault) rolls everything back, the answer is a 5xx, and the provider's retry applies it cleanly.

WHAT THE SAVED PAGES SAY (docs/vendor-contract/stripe/webhooks-signatures.txt, billing-subscriptions-webhooks.txt):
  "Webhook endpoints might occasionally receive the same event more than once. You can guard against duplicated event receipts by logging the event IDs
  you've processed, and then not processing already-logged events."
  "In some cases, two separate Event objects are generated and sent. To identify these duplicates, use the ID of the object in data.object along with the
  event.type."  Every money step here is keyed on the OBJECT (the payment intent, the invoice, the refunded total), so two events for one object credit once.
  "Stripe doesn't guarantee the delivery of events in the order that they're generated." and "Don't use created to determine event order or whether
  you've already processed an event. Track event IDs to identify duplicate deliveries instead."  So an event that cannot be applied yet is HELD, not
  dropped, and reprocess_held applies it when what it waited for has arrived.
  "Quickly returns a successful status code (2xx) before any complex logic that might cause a timeout." Not met: this receiver applies the event before it
  answers (one short database transaction). A provider with a slow handler would queue the event first; that is not done here.
  "In live mode, if your webhook endpoint doesn't respond properly, Stripe continues retrying the webhook notification for up to 3 days with an
  exponential back off." which is why a fault here is a 5xx and a held event is not.

THE FIVE ANSWERS (handle_http): 200 processed, duplicate, ignored, held or dead; 400 a rejected event (the reason is logged by the caller, never sent); 503
unroutable, so the provider retries. A held event is a 200: it is stored and will be applied, and a retry would only repeat the wait. A dead event is a 200 too: it
is stored with its reason, will never apply by trying again, and waits for a person (dead_letters, requeue_dead).

DISPUTES (charge.dispute.created, updated, funds_withdrawn and closed) are applied by disputes.py. EVERY ATTEMPT leaves one append-only row in billing_webhook_audit (_record).
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

import asyncpg

from app.db import Database

from . import disputes, payments, payout_events, signature, subscriptions
from .errors import NoSubscription, UnknownPlan, WebhookRejected, WebhookUnroutable

log = logging.getLogger("billing.webhooks")

#: the event types this module acts on. Any other verified event is stored as ignored.
HANDLED = ("payment_intent.succeeded", "payment_intent.payment_failed", "charge.refunded", "charge.dispute.created", "charge.dispute.closed",
           "charge.dispute.updated", "charge.dispute.funds_withdrawn",
           "invoice.paid", "invoice.payment_failed", "customer.subscription.updated", "customer.subscription.deleted",
           "checkout.session.completed", "checkout.session.async_payment_succeeded", "checkout.session.async_payment_failed",
           "payment_intent.canceled", "refund.failed", "refund.updated", "charge.refund.updated") + payout_events.TYPES

#: a held event that has been tried this many times is dead-lettered: it stays stored, is never retried by itself, and `requeue_dead` puts it back
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class Received:
    """`status`: processed (applied now), duplicate (this event id was seen; nothing written), ignored (a type or an older state we do not act on),
    held (stored; waiting for something and retried by reprocess_held) or dead (stored and set aside: it cannot be applied, see dead_letters)."""
    status: str
    event_id: str
    event_type: str
    tenant_id: str
    detail: str


def _shape(event: Any) -> dict[str, Any]:
    """The few fields every handler needs, checked once. A verified body that is not an event is rejected, not guessed at."""
    if not isinstance(event, dict):
        raise WebhookRejected("body is not an object")
    obj = (event.get("data") or {}).get("object") if isinstance(event.get("data"), dict) else None
    if not isinstance(event.get("id"), str) or not event["id"] or not isinstance(event.get("type"), str) or not isinstance(obj, dict):
        raise WebhookRejected("not an event")
    if not isinstance(event.get("created"), int) or isinstance(event.get("created"), bool):
        raise WebhookRejected("no created time")
    if len(event["id"]) > 255:
        raise WebhookRejected("event id too long")
    return event


def _uuid_or_none(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


async def find_tenant(router: Database, event_type: str, obj: Mapping[str, Any], account: str | None = None) -> str | None:
    """Whose event is this, from our own rows. `router` is a Database connected as billing_router. None when nothing of ours matches yet."""
    async with router.unscoped() as conn:
        if event_type.startswith("payment_intent."):
            rows = await conn.fetch("select tenant_id from billing_payment where provider_payment_id = $1", obj.get("id"))
            if not rows and _uuid_or_none((obj.get("metadata") or {}).get("payment_id")):
                rows = await conn.fetch("select tenant_id from billing_payment where id = $1::uuid", _uuid_or_none(obj["metadata"]["payment_id"]))
        elif event_type.startswith("checkout.session."):
            # a session names the payment intent only once the buyer has paid, so route by it when it is there and otherwise by the payment id we put on the session
            rows = await conn.fetch("select tenant_id from billing_payment where provider_payment_id = $1", obj.get("payment_intent")) if obj.get("payment_intent") else []
            if not rows and _uuid_or_none((obj.get("metadata") or {}).get("payment_id")):
                rows = await conn.fetch("select tenant_id from billing_payment where id = $1::uuid", _uuid_or_none(obj["metadata"]["payment_id"]))
        elif event_type.startswith(("charge.", "refund.")):
            rows = await conn.fetch("select tenant_id from billing_payment where provider_payment_id = $1", obj.get("payment_intent")) if obj.get("payment_intent") else []
        elif event_type.startswith("invoice."):
            sub_id = (((obj.get("parent") or {}).get("subscription_details") or {}).get("subscription")) or obj.get("subscription")
            rows = await conn.fetch("select tenant_id from billing_subscription where provider_customer_id = $1 or provider_subscription_id = $2",
                                    obj.get("customer"), sub_id)
        elif event_type.startswith("customer.subscription."):
            rows = await conn.fetch("select tenant_id from billing_subscription where provider_subscription_id = $1 or provider_customer_id = $2",
                                    obj.get("id"), obj.get("customer"))
        elif event_type in payout_events.TYPES:
            rows = await payout_events.find_tenants(conn, event_type, obj, account)
        else:
            rows = []
        tenants = {str(r["tenant_id"]) for r in rows}
    if len(tenants) != 1:
        return None
    tenant = tenants.pop()
    named = (obj.get("metadata") or {}).get("tenant_id") if isinstance(obj.get("metadata"), dict) else None
    if named and _uuid_or_none(named) != tenant:
        raise WebhookUnroutable("the event names a different tenant than the one its payment belongs to")
    return tenant


async def _dispatch(conn: asyncpg.Connection, tenant_id: str, event: Mapping[str, Any]) -> tuple[str, str]:
    """Apply one event. Returns (status, detail) with status processed, ignored or held. Runs inside a savepoint, so a refusal leaves nothing behind."""
    et, obj, created = event["type"], event["data"]["object"], int(event["created"])
    at = datetime.fromtimestamp(created, tz=timezone.utc)
    if et == "payment_intent.succeeded":
        out = await payments.settle_succeeded(conn, tenant_id, obj, at=at)
        return "processed", "credited %d %s (%s)" % (out.amount_minor, out.currency, out.status)
    if et == "payment_intent.payment_failed":
        result = await payments.settle_failed(conn, tenant_id, obj)
        return ("processed", "recorded the failure, credited nothing") if result == "failed" else ("ignored", "the payment had already succeeded or failed")
    if et in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        # `completed` also fires for a session whose money has not arrived (a bank debit started through Checkout): credit only on a paid session, the async event follows for the rest
        if obj.get("payment_status") != "paid" or not obj.get("payment_intent"):
            return "ignored", "the session is %s, nothing to credit yet" % (obj.get("payment_status") or "not paid")
        out = await payments.settle_succeeded(conn, tenant_id, {"id": obj["payment_intent"], "amount": obj["amount_total"], "currency": obj["currency"],
                                                                "metadata": obj.get("metadata") or {}}, at=at)
        return "processed", "credited %d %s from a paid checkout session (%s)" % (out.amount_minor, out.currency, out.status)
    if et == "checkout.session.async_payment_failed":
        result = await payments.settle_failed(conn, tenant_id, {"id": obj.get("payment_intent") or obj["id"], "amount": obj["amount_total"], "currency": obj["currency"],
                                                                "metadata": obj.get("metadata") or {}, "last_payment_error": {"code": "async_payment_failed", "message": "The delayed payment failed."}})
        return ("processed", "recorded the failure, credited nothing") if result == "failed" else ("ignored", "the payment had already succeeded or failed")
    if et == "charge.refunded":
        return await payments.apply_refund(conn, tenant_id, obj, at=at)
    if et in ("refund.failed", "refund.updated", "charge.refund.updated"):
        if obj.get("status") not in ("failed", "canceled"):
            return "ignored", "the refund is %s" % (obj.get("status") or "unchanged")
        return await payments.apply_refund_failed(conn, tenant_id, obj, at=at)
    if et == "payment_intent.canceled":
        result = await payments.settle_failed(conn, tenant_id, {**obj, "last_payment_error": obj.get("last_payment_error") or {"code": "canceled", "message": "The payment was cancelled."}})
        return ("processed", "recorded the cancellation, credited nothing") if result == "failed" else ("ignored", "the payment had already succeeded or failed")
    if et == "charge.dispute.created":
        return await disputes.apply_created(conn, tenant_id, obj, at=at)
    if et == "charge.dispute.closed":
        return await disputes.apply_closed(conn, tenant_id, obj, at=at)
    if et in ("charge.dispute.updated", "charge.dispute.funds_withdrawn"):
        return await disputes.apply_changed(conn, tenant_id, obj, at=at)
    if et == "invoice.paid":
        return await subscriptions.on_invoice_paid(conn, tenant_id, obj, created, at=at)
    if et == "invoice.payment_failed":
        return await subscriptions.on_invoice_payment_failed(conn, tenant_id, obj, created)
    if et == "customer.subscription.updated":
        return await subscriptions.on_subscription_updated(conn, tenant_id, obj, created)
    if et == "customer.subscription.deleted":
        return await subscriptions.on_subscription_deleted(conn, tenant_id, obj, created)
    if et in payout_events.TYPES:
        return await payout_events.apply(conn, tenant_id, event, at)
    return "ignored", "an event type this module does not act on"


async def _apply(conn: asyncpg.Connection, tenant_id: str, event: Mapping[str, Any]) -> tuple[str, str]:
    """_dispatch inside a savepoint. A known refusal (a payment that does not match what we asked for, a subscription we do not hold) becomes a HELD event
    with its reason. A body missing a field it needs can never be applied by trying again, so it is DEAD at once. Anything else (a database fault, a ledger
    invariant) propagates and rolls the whole delivery back, claim included."""
    try:
        async with conn.transaction():
            return await _dispatch(conn, tenant_id, event)
    except (payments.PaymentMismatch, NoSubscription, UnknownPlan) as exc:
        return "held", str(exc)[:300]
    except (KeyError, TypeError, ValueError) as exc:
        return "dead", ("malformed %s: %s" % (event["type"], exc))[:300]


async def _record(conn: asyncpg.Connection, tenant_id: str, event: Mapping[str, Any], status: str, detail: str, *, count_attempt: bool = True) -> tuple[str, str]:
    """Write the outcome of one attempt on the claimed event row, and one audit row for it. A held event that has now been tried MAX_ATTEMPTS times becomes dead
    and a notice is queued. `count_attempt` is False for the automatic retry that runs when something the event waited for lands: that retry is not the
    event's fault if it is still waiting, so it neither counts nor writes an audit row unless the event moved."""
    row = await conn.fetchrow("select attempts from billing_webhook_event where tenant_id = $1::uuid and provider_event_id = $2 for update", tenant_id, event["id"])
    attempts = int(row["attempts"]) + (1 if count_attempt else 0)
    if status == "held" and attempts >= MAX_ATTEMPTS:
        status, detail = "dead", ("gave up after %d attempts: %s" % (attempts, detail))[:300]
    await conn.execute(
        "update billing_webhook_event set status = $3, detail = $4, attempts = $5, processed_at = case when $3 = 'held' then null else now() end "
        "where tenant_id = $1::uuid and provider_event_id = $2", tenant_id, event["id"], status, detail, attempts)
    if count_attempt or status != "held":
        await conn.execute(
            "insert into billing_webhook_audit (tenant_id, provider_event_id, event_type, subject_ref, status, detail, attempt) values ($1::uuid, $2, $3, $4, $5, $6, $7)",
            tenant_id, event["id"], event["type"], str(event["data"]["object"].get("id") or "")[:255] or None, status, detail, max(attempts, 1))
    if status == "dead":
        await payments.notify(conn, tenant_id, "dead_letter", event["id"], "Provider event %s (%s) could not be applied and was set aside: %s" % (event["id"], event["type"], detail))
    return status, detail


async def process(db: Database, tenant_id: str, event: Mapping[str, Any]) -> Received:
    """Write one verified event once and apply it, in one tenant transaction. A repeat of a processed or ignored id writes nothing; a repeat of a held id
    tries it again."""
    async with db.tenant(tenant_id) as conn:
        inserted = await conn.fetchrow(
            """insert into billing_webhook_event (tenant_id, provider_event_id, event_type, status, detail, payload)
               values ($1::uuid, $2, $3, 'held', 'being applied', $4::jsonb) on conflict (tenant_id, provider_event_id) do nothing returning id""",
            tenant_id, event["id"], event["type"], json.dumps(event))
        if inserted is None:
            seen = await conn.fetchrow("select * from billing_webhook_event where tenant_id = $1::uuid and provider_event_id = $2 for update", tenant_id, event["id"])
            if seen["status"] != "held":
                return Received("duplicate", event["id"], event["type"], tenant_id, "already %s: %s" % (seen["status"], seen["detail"] or ""))
            event = json.loads(seen["payload"]) if isinstance(seen["payload"], str) else dict(seen["payload"])
        status, detail = await _apply(conn, tenant_id, event)
        status, detail = await _record(conn, tenant_id, event, status, detail)
        if status == "processed" and event["type"] in ("payment_intent.succeeded", "invoice.paid", "charge.dispute.created", "charge.refunded", "checkout.session.completed", "checkout.session.async_payment_succeeded"):
            await _reprocess_held(conn, tenant_id, skip=event["id"], count_attempt=False)
        return Received(status, event["id"], event["type"], tenant_id, detail)


async def _reprocess_held(conn: asyncpg.Connection, tenant_id: str, skip: str | None = None, *, count_attempt: bool = True) -> list[Received]:
    rows = await conn.fetch("select provider_event_id, payload from billing_webhook_event where tenant_id = $1::uuid and status = 'held' and provider_event_id <> $2 "
                            "order by id for update", tenant_id, skip or "")
    done: list[Received] = []
    for row in rows:
        event = json.loads(row["payload"]) if isinstance(row["payload"], str) else dict(row["payload"])
        status, detail = await _apply(conn, tenant_id, event)
        status, detail = await _record(conn, tenant_id, event, status, detail, count_attempt=count_attempt)
        if status != "held":
            done.append(Received(status, row["provider_event_id"], event["type"], tenant_id, detail))
    return done


async def reprocess_held(db: Database, tenant_id: str) -> list[Received]:
    """Try every held event of the tenant again, oldest first (a refund that waited for its payment, a refund the wallet could not yet cover). Each try counts
    toward MAX_ATTEMPTS. Returns the ones that moved (applied, ignored or dead)."""
    async with db.tenant(tenant_id) as conn:
        return await _reprocess_held(conn, tenant_id)


async def dead_letters(db: Database, tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's dead events, oldest first: what they were and why they were set aside."""
    async with db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select provider_event_id, event_type, detail, attempts, received_at from billing_webhook_event where tenant_id = $1::uuid and status = 'dead' order by id", tenant_id)
    return [dict(r) for r in rows]


async def requeue_dead(db: Database, tenant_id: str, provider_event_id: str) -> Received | None:
    """Put one dead event back to held with its attempts cleared and try it once (after the cause was fixed). None when there is no such dead event."""
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select payload from billing_webhook_event where tenant_id = $1::uuid and provider_event_id = $2 and status = 'dead' for update", tenant_id, provider_event_id)
        if row is None:
            return None
        event = json.loads(row["payload"]) if isinstance(row["payload"], str) else dict(row["payload"])
        await conn.execute("update billing_webhook_event set status = 'held', detail = 'requeued', attempts = 0 where tenant_id = $1::uuid and provider_event_id = $2", tenant_id, provider_event_id)
        status, detail = await _apply(conn, tenant_id, event)
        status, detail = await _record(conn, tenant_id, event, status, detail)
        return Received(status, provider_event_id, event["type"], tenant_id, detail)


#: A verifier takes (payload, header, secrets, now=, tolerance=) and raises WebhookRejected for an event that is not authentic or not recent.
Verifier = Callable[..., Any]


async def receive(db: Database, router: Database, payload: bytes, header: str | None, secrets: Sequence[str], *, now: float | None = None,
                  tolerance: int = signature.DEFAULT_TOLERANCE_SECONDS, verify: Verifier = signature.verify) -> Received:
    """The whole receiver. Raises WebhookRejected (not authentic, stale or malformed) or WebhookUnroutable (nobody's event yet)."""
    verify(payload, header, secrets, now=time.time() if now is None else now, tolerance=tolerance)
    try:
        event = _shape(json.loads(payload))
    except ValueError as exc:       # not JSON; WebhookRejected is not a ValueError, so it passes through untouched
        raise WebhookRejected("body is not JSON") from exc
    tenant = await find_tenant(router, event["type"], event["data"]["object"], event.get("account"))
    if tenant is None:
        raise WebhookUnroutable("no payment, subscription or rep payout of ours matches %s %s" % (event["type"], event["id"]))
    return await process(db, tenant, event)


async def handle_http(db: Database, router: Database, payload: bytes, header: str | None, secrets: Sequence[str], *, now: float | None = None,
                      tolerance: int = signature.DEFAULT_TOLERANCE_SECONDS, verify: Verifier = signature.verify) -> tuple[int, dict[str, Any]]:
    """`receive` as an HTTP answer (status, JSON body). The reason for a rejection goes to our log and never into the body."""
    try:
        got = await receive(db, router, payload, header, secrets, now=now, tolerance=tolerance, verify=verify)
    except WebhookRejected as exc:
        log.warning("webhook rejected: %s", exc.reason)
        return 400, {"error": "invalid webhook"}
    except WebhookUnroutable as exc:
        log.warning("webhook not routable yet: %s", exc)
        return 503, {"error": "not routable yet, send again"}
    return 200, {"received": True, "status": got.status, "event": got.event_id}

