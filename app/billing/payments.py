"""Payments: ask the provider for money, record what happened, and credit the wallet only when the provider says the money arrived.

THE FLOW OF A TOP-UP, and where each protection sits:

  1. One short transaction writes a `billing_payment` row with OUR idempotency key and the key we will send the provider. It is committed BEFORE the
     provider is called, so a crash after the call can always find the row and call again with the same key. A second request with the same key and the
     same content finds that row and does not make another; with different content it raises IdempotencyConflict.
  2. The provider is called with NO database transaction open (a slow network call must not hold a lock). The client retries with the same key.
  3. A second short transaction records the answer. A card error is a clear no: the row becomes `failed` with the provider's code, a notification is
     queued, and NOTHING is credited (the table also forbids a failed payment with credit). A timeout that ran out of attempts becomes `unknown` and is
     settled later with the same key, never by creating again.
  4. The wallet is credited by `settle_succeeded`, called from the `payment_intent.succeeded` event or from `refresh_payment` (which asks the provider),
     whichever comes first. Both end in wallet.top_up, which is keyed on the provider's payment id, so the second route finds the first's transaction and
     writes nothing.

A BANK DEBIT (ACH, method_type "us_bank_account") takes the same road with one difference that matters: the provider answers `processing`, never `succeeded`, because the debit takes days to
clear. The row is `processing`, nothing is credited, and the wallet (or the invoice the payment was made for) is settled only by the signed `payment_intent.succeeded` event. A return after
processing arrives as `payment_intent.payment_failed`: `settle_failed` records a failed payment and queues a notice, and nothing was ever credited. A repeat of either event writes nothing.

A payment made for an invoice (purpose "invoice") never credits the wallet: `settle_succeeded` hands it to billing/invoices.py, which books the invoice's payment instead.

A refund is asked of the provider with a key derived from ours (`request_refund`), and the ledger moves only when the provider's `charge.refunded` event
arrives (`apply_refund`), reversing exactly the amount newly refunded. Posting from the answer to the request as well would be a second route to the same
reversal.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

import asyncpg

from app.access.engine import engine_actor
from app.db import Database

from app.price_watch.money import format_minor
from . import ledger, wallet
from .errors import BillingError, IdempotencyConflict
from .provider import CardDeclined, OutcomeUnknown, PaymentIntent, PaymentProvider, ProviderError, ProviderUnavailable, RequestRejected


class PaymentMismatch(BillingError):
    """The provider reports a payment that does not match what we asked for (another amount or currency). Not credited; the event is held."""


@dataclass(frozen=True)
class PaymentResult:
    """`status` is the payment row's: created (not yet answered, safe to ask again with the same key), processing, succeeded, failed or unknown."""
    payment_id: str
    status: str
    provider_payment_id: str | None
    failure_code: str | None
    failure_message: str | None
    replayed: bool


def _result(row: asyncpg.Record, replayed: bool) -> PaymentResult:
    return PaymentResult(str(row["id"]), row["status"], row["provider_payment_id"], row["failure_code"], row["failure_message"], replayed)


# status moves forward only. succeeded is final; a late "failed" or "processing" never undoes it.
_ADVANCE = """case when status = 'succeeded' then status
                    when $NEW = 'succeeded' then 'succeeded'
                    when status = 'failed' then status
                    else $NEW end"""


async def _set_status(conn: asyncpg.Connection, payment_id: str, new: str, **kw: Any) -> asyncpg.Record:
    """Record what the provider answered on the payment row. This is the engine's own bookkeeping, so it runs as the engine (engine_actor) even when the transaction was opened for a
    portal user: a clinic may create its payment but may never edit one, and the status here follows the provider, not the user."""
    async with engine_actor(conn):
        return await _set_status_as_caller(conn, payment_id, new, **kw)


async def _set_status_as_caller(conn: asyncpg.Connection, payment_id: str, new: str, *, provider_payment_id: str | None = None, code: str | None = None,
                                message: str | None = None) -> asyncpg.Record:
    return await conn.fetchrow(
        """update billing_payment set status = %s, provider_payment_id = coalesce(provider_payment_id, $3),
               failure_code = case when status = 'succeeded' then failure_code else coalesce($4, failure_code) end,
               failure_message = case when status = 'succeeded' then failure_message else coalesce($5, failure_message) end,
               updated_at = now()
         where id = $1::uuid returning *""" % _ADVANCE.replace("$NEW", "$2"), payment_id, new, provider_payment_id, code, message)


#: Kept on a `created` payment whose call ended with nothing made at the provider: it may be given up, unless it is being asked again.
log = logging.getLogger("billing.payments")
NOT_SENT = "provider_unavailable"
#: A card intent left in one of these waits for the buyer to do something on their own screen (3-D Secure), and this hub has no screen to give them.
NEEDS_BUYER = ("requires_action", "requires_confirmation", "requires_payment_method")
#: A payment still unanswered after this long was cut off while it was being sent; the provider is asked whether it ever had it.
ABANDONED_MINUTES = 15
#: A payment whose answer was lost waits longer before "the provider does not have it" is believed: Stripe says its search can be up to an hour behind.
UNKNOWN_MINUTES = 120
#: Stripe forgets an idempotency key after a day. Past this the same key makes a second charge, so the provider is only asked what it holds.
KEY_HOURS = 23


async def _mark_unsent(conn: asyncpg.Connection, payment_id: str, code: str | None) -> asyncpg.Record | None:
    async with engine_actor(conn):
        return await conn.fetchrow("update billing_payment set failure_code = $2, updated_at = now() where id = $1::uuid and status = 'created' returning *", payment_id, code)


async def release_unsent(conn: asyncpg.Connection, payment_id: str) -> bool:
    """Give up a payment the provider never received, so the invoice can be paid another way or voided. False while it is being asked again."""
    async with engine_actor(conn):
        return await conn.fetchval("update billing_payment set status = 'failed', updated_at = now() where id = $1::uuid and status = 'created' and failure_code = $2 returning true",
                                   payment_id, NOT_SENT) is not None


async def start_topup(db: Database, provider: PaymentProvider, tenant_id: str, *, amount_minor: int, currency: str, payment_method: str, key: str,
                      method_type: str = "card", customer: str | None = None, mandate: str | None = None, purpose: str = "topup", invoice_id: str | None = None,
                      clinic_id: str | None = None) -> PaymentResult:
    """Ask the provider for `amount_minor` with a payment method token (never a card number). Safe to call again with the same key. `method_type` is card, or us_bank_account for a
    bank debit (US dollars only, with the `customer` the account belongs to and the `mandate` they accepted). `purpose` invoice (with its `invoice_id` and `clinic_id`) makes a payment that
    pays an invoice and never credits the wallet."""
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise ValueError("an amount is a positive integer in minor units, got %r" % (amount_minor,))
    if method_type not in ("card", "us_bank_account"):
        raise ValueError("a payment method type is card or us_bank_account, got %r" % (method_type,))
    if method_type == "us_bank_account" and (currency.upper() != "USD" or not customer or not mandate):
        raise ValueError("a bank debit is in USD and needs the customer and the mandate")
    if purpose not in ("topup", "invoice") or (purpose == "invoice") != (invoice_id is not None):
        raise ValueError("a payment for an invoice names the invoice, and only that kind does")
    extra = {} if method_type == "card" and purpose == "topup" else {"method_type": method_type, "customer": customer, "mandate": mandate, "purpose": purpose, "invoice_id": invoice_id}
    req = ledger.request_hash("start_topup", amount_minor=amount_minor, currency=currency, payment_method=payment_method, **extra)
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and idempotency_key = $2", tenant_id, key)
        created_now = False
        if row is None:
            row = await conn.fetchrow(
                """insert into billing_payment (tenant_id, idempotency_key, request_hash, provider_idempotency_key, amount_minor, currency, payment_method_ref,
                                                payment_method_type, customer_ref, mandate_ref, purpose, invoice_id, clinic_id)
                   values ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::uuid, $13::uuid) on conflict (tenant_id, idempotency_key) do nothing returning *""",
                tenant_id, key, req, "pay-%s" % uuid.uuid4(), amount_minor, currency, payment_method, method_type, customer, mandate, purpose, invoice_id, clinic_id)
            created_now = row is not None
            if row is None:       # a concurrent copy of this very request won the insert; read what it wrote
                row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and idempotency_key = $2", tenant_id, key)
        if row["request_hash"] != req:
            raise IdempotencyConflict(key)
    # a row already answered (processing, succeeded, failed) is returned as it is; created and unknown are asked again, with the SAME provider key
    if row["status"] not in ("created", "unknown"):
        return _result(row, replayed=True)
    if not created_now and await _too_old_to_send(db, tenant_id, str(row["id"])):
        return await refresh_payment(db, provider, tenant_id, str(row["id"]))
    if row["failure_code"] == NOT_SENT:
        # taken back before the provider is asked, so nothing gives this payment up while it is on its way
        async with db.tenant(tenant_id) as conn:
            taken = await _mark_unsent(conn, str(row["id"]), None)
            if taken is None:
                return _result(await conn.fetchrow("select * from billing_payment where id = $1::uuid", str(row["id"])), replayed=True)
        row = taken
    metadata = {"tenant_id": tenant_id, "payment_id": str(row["id"])}
    if invoice_id is not None:
        metadata["invoice_id"] = invoice_id
    try:
        pi = await provider.create_payment_intent(
            amount_minor=amount_minor, currency=currency, payment_method=payment_method,
            metadata=metadata, idempotency_key=row["provider_idempotency_key"], **_bank_debit_kwargs(row))
    except CardDeclined as exc:
        async with db.tenant(tenant_id) as conn:
            updated = await _set_status(conn, str(row["id"]), "failed", provider_payment_id=exc.payment_intent_id, code=exc.decline_code or exc.code, message=exc.message)
            if updated["status"] == "failed":
                await notify(conn, tenant_id, "payment_failed", exc.payment_intent_id or str(row["id"]),
                             "A payment of %s was declined: %s" % (said_money(amount_minor, currency), exc.decline_code or exc.code or "declined"))
        return _result(updated, replayed=not created_now)
    except RequestRejected as exc:
        async with db.tenant(tenant_id) as conn:
            updated = await _set_status(conn, str(row["id"]), "failed", code=exc.code or exc.error_type or "rejected", message=exc.message)
            if updated["status"] == "failed":
                await notify(conn, tenant_id, "payment_failed", str(row["id"]), "A payment of %s was refused by the provider: %s" % (said_money(amount_minor, currency), exc.message))
        return _result(updated, replayed=not created_now)
    except OutcomeUnknown as exc:
        async with db.tenant(tenant_id) as conn:
            updated = await _set_status(conn, str(row["id"]), "unknown", code="outcome_unknown", message=str(exc)[:300])
        return _result(updated, replayed=not created_now)
    except ProviderUnavailable:
        # nothing was created at the provider; still 'created', ask again with the same key. A row whose outcome is unknown is never marked
        async with db.tenant(tenant_id) as conn:
            marked = await _mark_unsent(conn, str(row["id"]), NOT_SENT) if row["status"] == "created" else None
        return _result(marked or row, replayed=not created_now)
    if method_type == "card" and pi.status in NEEDS_BUYER:
        updated = await _refuse_card(db, provider, tenant_id, row, pi)
        return _result(updated, replayed=not created_now)
    async with db.tenant(tenant_id) as conn:
        updated = await _set_status(conn, str(row["id"]), "succeeded" if pi.succeeded else "processing", provider_payment_id=pi.id)
    return _result(updated, replayed=not created_now)


async def _too_old_to_send(db: Database, tenant_id: str, payment_id: str) -> bool:
    """The key no longer protects it. One marked as never sent is still safe to send: the provider holds nothing for it."""
    async with db.tenant(tenant_id) as conn:
        return bool(await conn.fetchval("select created_at < now() - make_interval(hours => $2) and failure_code is distinct from $3 from billing_payment where id = $1::uuid",
                                        payment_id, KEY_HOURS, NOT_SENT))


async def _refuse_card(db: Database, provider: PaymentProvider, tenant_id: str, row: asyncpg.Record, pi: Any) -> asyncpg.Record:
    """Give up a card that asks the buyer to confirm, so the invoice can be paid another way. The intent is cancelled at the provider as well."""
    try:
        await provider.cancel_payment_intent(pi.id)
    except ProviderError:
        log.warning("could not cancel %s at the provider", pi.id)
    message = "This card asks for a confirmation step that cannot be done here. Use another card, a bank debit or the wallet."
    async with db.tenant(tenant_id) as conn:
        updated = await _set_status(conn, str(row["id"]), "failed", provider_payment_id=pi.id, code="authentication_required", message=message)
        if updated["status"] == "failed":
            await notify(conn, tenant_id, "payment_failed", pi.id, "A payment of %s failed: authentication_required" % said_money(row["amount_minor"], row["currency"].strip()))
    return updated


async def settle_abandoned(db: Database, provider: PaymentProvider | None, tenant_id: str, invoice_id: str) -> None:
    """An invoice's payment that was cut off while being sent (a stopped process), or whose answer never came, would block it for good. After ABANDONED_MINUTES, or UNKNOWN_MINUTES for a
    lost answer, the provider is asked: one it holds is settled by its answer, one it never had is given up. Nothing is ever created here, so nobody is charged by this."""
    if provider is None:
        return
    try:
        async with db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "select * from billing_payment where invoice_id = $1::uuid and (status = 'created' and failure_code is null and updated_at < now() - make_interval(mins => $2) "
                "or status = 'unknown' and updated_at < now() - make_interval(mins => $3))",
                invoice_id, ABANDONED_MINUTES, UNKNOWN_MINUTES)
    except asyncpg.DataError:       # an id that is not a uuid is answered by the caller
        return
    if row is None:
        return
    try:
        found = await provider.find_payment_intent("payment_id", str(row["id"]))
    except ProviderError:
        return
    engine = getattr(db, "engine", db)
    async with engine.tenant(tenant_id) as conn:
        if found is None:
            await conn.execute("update billing_payment set status = 'failed', failure_code = 'abandoned', updated_at = now() where id = $1::uuid and status = $2", str(row["id"]), row["status"])
            return
        await _set_status(conn, str(row["id"]), "processing", provider_payment_id=found.id)
    if row["payment_method_type"] == "card" and found.status in NEEDS_BUYER:
        await _refuse_card(engine, provider, tenant_id, row, found)
        return
    await refresh_payment(engine, provider, tenant_id, str(row["id"]))


@dataclass(frozen=True)
class CheckoutResult:
    """`url` is the hosted Checkout page to send the buyer to. The wallet is NOT credited here: only the signed `checkout.session.completed` event (a paid session) or the
    payment intent's own succeeded event does that, through settle_succeeded."""
    payment_id: str
    status: str
    session_id: str
    url: str | None
    replayed: bool


async def start_checkout(db: Database, provider: Any, tenant_id: str, *, amount_minor: int, currency: str, key: str, success_url: str, cancel_url: str,
                         product_name: str = "Wallet top-up") -> CheckoutResult:
    """Open a hosted Checkout page for a wallet top-up. Same protections as start_topup: our row is committed first with our key and the key sent to the provider, so asking
    again with the same key returns the SAME session (the provider replays it for the same key) and never a second one; the same key with different content is an
    IdempotencyConflict. Nothing is credited until the provider's signed event says the session was paid."""
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise ValueError("an amount is a positive integer in minor units, got %r" % (amount_minor,))
    req = ledger.request_hash("start_checkout", amount_minor=amount_minor, currency=currency, success_url=success_url, cancel_url=cancel_url, product_name=product_name)
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and idempotency_key = $2", tenant_id, key)
        created_now = False
        if row is None:
            row = await conn.fetchrow(
                """insert into billing_payment (tenant_id, idempotency_key, request_hash, provider_idempotency_key, amount_minor, currency)
                   values ($1::uuid, $2, $3, $4, $5, $6) on conflict (tenant_id, idempotency_key) do nothing returning *""",
                tenant_id, key, req, "cs-%s" % uuid.uuid4(), amount_minor, currency)
            created_now = row is not None
            if row is None:
                row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and idempotency_key = $2", tenant_id, key)
        if row["request_hash"] != req:
            raise IdempotencyConflict(key)
    if row["status"] in ("succeeded", "failed"):
        raise BillingError("this checkout was already %s" % row["status"])
    session = await provider.create_checkout_session(
        amount_minor=amount_minor, currency=currency, product_name=product_name, success_url=success_url, cancel_url=cancel_url,
        metadata={"tenant_id": tenant_id, "payment_id": str(row["id"])}, idempotency_key=row["provider_idempotency_key"])
    async with db.tenant(tenant_id) as conn:
        updated = await _set_status(conn, str(row["id"]), "processing")
    return CheckoutResult(str(updated["id"]), updated["status"], session.id, session.url, replayed=not created_now)


def _bank_debit_kwargs(row: asyncpg.Record) -> dict[str, str]:
    """The extra provider arguments of a bank debit, from the stored row; nothing for a card, so a card call is exactly what it always was."""
    if row["payment_method_type"] == "card":
        return {}
    return {"payment_method_type": row["payment_method_type"], "customer": row["customer_ref"], "mandate": row["mandate_ref"]}


def said_money(minor: int, currency: str) -> str:
    """2000 in USD is "20.00 USD": a notice is read by a person, who may pay the figure it names by hand."""
    return "%s %s" % (format_minor(int(minor), currency), currency)


async def notify(conn: asyncpg.Connection, tenant_id: str, kind: str, subject_ref: str | None, message: str) -> None:
    await conn.execute("insert into billing_notification (tenant_id, kind, subject_ref, message) values ($1::uuid, $2, $3, $4)", tenant_id, kind, subject_ref, message)


async def _find_payment(conn: asyncpg.Connection, tenant_id: str, intent_id: str, metadata: Mapping[str, Any]) -> asyncpg.Record | None:
    row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and provider_payment_id = $2 for update", tenant_id, intent_id)
    if row is None and metadata.get("payment_id"):
        try:
            uuid.UUID(str(metadata["payment_id"]))
        except ValueError:
            return None
        row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and id = $2::uuid for update", tenant_id, str(metadata["payment_id"]))
    return row


async def settle_succeeded(conn: asyncpg.Connection, tenant_id: str, intent: Mapping[str, Any], at: datetime | None = None) -> wallet.Outcome:
    """The provider says this payment intent succeeded: credit the wallet once. `intent` is the PaymentIntent object from an event or from retrieve."""
    intent_id, amount, currency = intent["id"], int(intent["amount"]), str(intent["currency"]).upper()
    metadata = intent.get("metadata") or {}
    # the wallet lock first, like every money command, so the payment row and the ledger move together
    await ledger.lock_wallet(conn, tenant_id, currency)
    row = await _find_payment(conn, tenant_id, intent_id, metadata)
    if row is None:
        # a payment we did not start (or whose row is not visible yet): record it from the event, which is signed, so it can be credited
        row = await conn.fetchrow(
            """insert into billing_payment (tenant_id, idempotency_key, request_hash, provider_idempotency_key, amount_minor, currency, status, provider_payment_id)
               values ($1::uuid, $2, $3, $4, $5, $6, 'processing', $7) returning *""",
            tenant_id, "provider:%s" % intent_id, ledger.request_hash("from_event", provider_ref=intent_id), "none", amount, currency, intent_id)
    if row["amount_minor"] != amount or row["currency"].strip() != currency:
        raise PaymentMismatch("payment %s asked for %d %s but the provider reports %d %s" % (intent_id, row["amount_minor"], row["currency"].strip(), amount, currency))
    if row["purpose"] == "invoice":
        from . import invoices      # here and not at the top: invoices.py imports this module
        return await invoices.settle_invoice_payment(conn, tenant_id, row, intent_id, at=at)
    outcome = await wallet.top_up(conn, tenant_id, amount_minor=amount, currency=currency, provider_ref=intent_id, at=at)
    await conn.execute(
        """update billing_payment set status = 'succeeded', provider_payment_id = $2, credited_minor = $3, failure_code = null, failure_message = null,
               updated_at = now() where id = $1::uuid""", str(row["id"]), intent_id, amount)
    return outcome


async def settle_failed(conn: asyncpg.Connection, tenant_id: str, intent: Mapping[str, Any]) -> str:
    """The provider says a payment attempt failed. Record the failure and queue a notice. Never credits, and never undoes a success that was already
    recorded (a late failure event for a payment that has since succeeded changes nothing). Returns 'failed' or 'ignored'."""
    intent_id = intent["id"]
    row = await _find_payment(conn, tenant_id, intent_id, intent.get("metadata") or {})
    err = intent.get("last_payment_error") or {}
    code = err.get("decline_code") or err.get("code") or "payment_failed"
    message = err.get("message") or "The payment failed."
    if row is None:
        row = await conn.fetchrow(
            """insert into billing_payment (tenant_id, idempotency_key, request_hash, provider_idempotency_key, amount_minor, currency, status, provider_payment_id)
               values ($1::uuid, $2, $3, $4, $5, $6, 'processing', $7) returning *""",
            tenant_id, "provider:%s" % intent_id, ledger.request_hash("from_event", provider_ref=intent_id), "none", int(intent["amount"]), str(intent["currency"]).upper(), intent_id)
    if row["status"] in ("succeeded", "failed"):
        return "ignored"
    await _set_status(conn, str(row["id"]), "failed", provider_payment_id=intent_id, code=code, message=message)
    await notify(conn, tenant_id, "payment_failed", intent_id, "A payment of %s failed: %s" % (said_money(row["amount_minor"], row["currency"].strip()), code))
    return "failed"


async def refresh_payment(db: Database, provider: PaymentProvider, tenant_id: str, payment_id: str) -> PaymentResult:
    """Ask the provider where a payment stands (for a lost webhook or an unknown outcome) and settle it. Uses the stored provider id, or, for an unknown
    outcome that never got one, the same idempotency key: the provider answers with the first result and creates nothing. Once the key has been forgotten
    (KEY_HOURS) the provider is only searched: what it holds is settled, and what it never had is given up with nothing charged."""
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select * from billing_payment where id = $1::uuid", payment_id)
    if row is None:
        raise BillingError("no such payment")
    if row["provider_payment_id"]:
        pi = await provider.retrieve_payment_intent(row["provider_payment_id"])
    elif row["status"] in ("created", "unknown") and await _too_old_to_send(db, tenant_id, payment_id):
        try:
            pi = await provider.find_payment_intent("payment_id", payment_id)
        except ProviderError:
            return _result(row, replayed=True)
        if pi is None:
            async with db.tenant(tenant_id) as conn:
                async with engine_actor(conn):
                    await conn.execute("update billing_payment set status = 'failed', failure_code = 'abandoned', failure_message = $3, updated_at = now() "
                                       "where id = $1::uuid and status = $2", payment_id, row["status"], "The provider has no such payment, so nothing was charged. Pay again.")
                return _result(await conn.fetchrow("select * from billing_payment where id = $1::uuid", payment_id), replayed=True)
        if row["payment_method_type"] == "card" and pi.status in NEEDS_BUYER and not pi.error_code:
            return _result(await _refuse_card(db, provider, tenant_id, row, pi), replayed=True)
    else:
        try:
            pi = await provider.create_payment_intent(
                amount_minor=row["amount_minor"], currency=row["currency"].strip(), payment_method=row["payment_method_ref"] or "", **_bank_debit_kwargs(row),
                metadata={"tenant_id": tenant_id, "payment_id": payment_id, **({"invoice_id": str(row["invoice_id"])} if row["invoice_id"] else {})},
                idempotency_key=row["provider_idempotency_key"])
        except CardDeclined as exc:
            async with db.tenant(tenant_id) as conn:
                await settle_failed(conn, tenant_id, {"id": exc.payment_intent_id or "unknown-" + payment_id, "amount": row["amount_minor"], "currency": row["currency"],
                                                      "metadata": {"payment_id": payment_id},
                                                      "last_payment_error": {"code": exc.code, "decline_code": exc.decline_code, "message": exc.message}})
                row = await conn.fetchrow("select * from billing_payment where id = $1::uuid", payment_id)
            return _result(row, replayed=True)
    async with db.tenant(tenant_id) as conn:
        if pi.succeeded:
            await settle_succeeded(conn, tenant_id, {"id": pi.id, "amount": pi.amount, "currency": pi.currency, "metadata": pi.metadata})
        elif pi.status == "requires_payment_method" and pi.error_code:
            await settle_failed(conn, tenant_id, {"id": pi.id, "amount": pi.amount, "currency": pi.currency, "metadata": pi.metadata,
                                                  "last_payment_error": {"code": pi.error_code, "message": pi.error_message}})
        else:
            await _set_status(conn, payment_id, "processing", provider_payment_id=pi.id)
        row = await conn.fetchrow("select * from billing_payment where id = $1::uuid", payment_id)
    return _result(row, replayed=True)


async def request_refund(db: Database, provider: PaymentProvider, tenant_id: str, payment_id: str, *, amount_minor: int, key: str) -> Any:
    """Ask the provider to refund part or all of a succeeded payment. The provider key is derived from ours and kept on the refund, which is looked for first:
    asking twice refunds once, also after the provider has forgotten the key. The wallet is not touched here: it moves when the provider's charge.refunded
    event arrives (apply_refund)."""
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise ValueError("an amount is a positive integer in minor units, got %r" % (amount_minor,))
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select * from billing_payment where id = $1::uuid", payment_id)
    if row is None or row["status"] != "succeeded" or not row["provider_payment_id"]:
        raise BillingError("only a succeeded payment can be refunded")
    if row["purpose"] == "invoice":
        raise BillingError("a payment made for an invoice is refunded through its invoice")
    if amount_minor > row["credited_minor"] - row["refunded_minor"]:
        raise BillingError("%d is more than the %d still refundable on this payment" % (amount_minor, row["credited_minor"] - row["refunded_minor"]))
    provider_key = "rf-" + hashlib.sha256(("%s|%s" % (tenant_id, key)).encode()).hexdigest()[:48]
    made = await provider.find_refund(payment_intent_id=row["provider_payment_id"], metadata_key="refund_key", metadata_value=provider_key)
    if made is not None:
        if made.amount != amount_minor:
            raise IdempotencyConflict(key)
        return made
    return await provider.create_refund(payment_intent_id=row["provider_payment_id"], amount_minor=amount_minor, idempotency_key=provider_key,
                                        metadata={"tenant_id": tenant_id, "payment_id": payment_id, "refund_key": provider_key})


async def apply_refund_failed(conn: asyncpg.Connection, tenant_id: str, refund: Mapping[str, Any], at: datetime | None = None) -> tuple[str, str]:
    """A refund the provider (or the buyer's bank) rejected after it was asked. An invoice's refund is undone in the books; a wallet top-up's was taken from the wallet, so staff are told."""
    intent_id = refund.get("payment_intent")
    if not intent_id:
        return "ignored", "the refund has no payment intent"
    row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and provider_payment_id = $2 for update", tenant_id, intent_id)
    if row is None:
        return "held", "the failed refund arrived before its payment was recorded"
    if row["purpose"] == "invoice":
        from . import invoices
        return await invoices.apply_refund_failed(conn, tenant_id, row, refund, at=at)
    # the provider says one failed refund with three events: staff are told once, or the customer could be paid three times
    if not await conn.fetchval("select 1 from billing_notification where tenant_id = $1::uuid and kind = 'refund_failed' and subject_ref = $2", tenant_id, str(refund["id"])):
        await notify(conn, tenant_id, "refund_failed", str(refund["id"]),
                     "A refund of %s of a wallet top-up failed at the payment provider, so the customer has not had the money. Check the wallet and pay them another way."
                     % said_money(refund["amount"], row["currency"].strip()))
    return "processed", "told staff about a failed refund"


async def apply_refund(conn: asyncpg.Connection, tenant_id: str, charge: Mapping[str, Any], at: datetime | None = None) -> tuple[str, str]:
    """A charge.refunded event: reverse what is newly refunded. The event carries the TOTAL refunded so far (`amount_refunded`), so the amount to reverse is
    that total minus what was already reversed. An older event (a smaller total) reverses nothing, a repeat reverses nothing, and the sum of the
    reversals is always exactly the provider's total. Returns (status, detail): processed, ignored or held."""
    intent_id = charge.get("payment_intent")
    total = int(charge["amount_refunded"])
    if not intent_id:
        return "ignored", "charge has no payment intent"
    row = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and provider_payment_id = $2 for update", tenant_id, intent_id)
    if row is None or row["status"] != "succeeded":
        return "held", "the refund arrived before its payment was recorded as succeeded"
    currency = row["currency"].strip()
    if str(charge.get("currency", "")).upper() != currency:
        return "held", "the refund is in %s and the payment in %s" % (str(charge.get("currency", "")).upper(), currency)
    if row["purpose"] == "invoice":
        from . import invoices
        return await invoices.apply_provider_refund(conn, tenant_id, row, total, at=at)
    if total > row["credited_minor"]:
        return "held", "refunded total %d is more than the %d credited" % (total, row["credited_minor"])
    delta = total - row["refunded_minor"]
    if delta <= 0:
        return "ignored", "already reversed up to %d" % row["refunded_minor"]
    outcome = await wallet.refund_topup(conn, tenant_id, amount_minor=delta, currency=currency, provider_ref="%s:refund:%d" % (intent_id, total), at=at)
    if not outcome.ok:
        said = "A refund of %s was made at the provider" % said_money(delta, currency)
        # every later top-up tries the held refund again: the notice is queued the first time only
        if not await conn.fetchval("select exists (select 1 from billing_notification where tenant_id = $1::uuid and kind = 'refund_held' and subject_ref = $2 and position($3 in message) = 1)",
                                   tenant_id, intent_id, said):
            await notify(conn, tenant_id, "refund_held", intent_id, "%s but the wallet holds only %s, so it was not reversed yet." % (said, said_money(outcome.balance_minor, currency)))
        return "held", "the wallet holds %d and the refund is %d" % (outcome.balance_minor, delta)
    await conn.execute("update billing_payment set refunded_minor = greatest(refunded_minor, $2), updated_at = now() where id = $1::uuid", str(row["id"]), total)
    return "processed", "reversed %d (total refunded %d)" % (delta, total)
