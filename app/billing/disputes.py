"""Stripe disputes: charge.dispute.created takes the disputed credit out of the wallet, charge.dispute.closed gives it back (won) or writes it off (lost).

The receiver (webhooks.py) has already verified the signature, routed the event to a tenant and claimed its id; these functions run inside its tenant
transaction and savepoint, so a fault here rolls the claim back with them and Stripe's retry applies the event cleanly.

THE MONEY, in the order it happens:

  created   a dispute whose status does not start with `warning` has already pulled the funds out of our Stripe balance, so the same amount stops being spendable:
            debit wallet, credit `disputes`, for what the wallet still holds up to the disputed amount. What the customer had already spent is not clawed back
            below zero; it is kept as shortfall_minor on the dispute row. A `warning_*` status is an inquiry that moved no funds, so only the row is written.
  won       the funds come back: debit `disputes`, credit wallet, for exactly what was held.
  lost      the funds are gone: debit `disputes`, credit provider_clearing, for exactly what was held, like a refund.

An inquiry can become a chargeback on the same dispute: Stripe then moves its status off `warning_*` (`charge.dispute.updated`, `charge.dispute.funds_withdrawn`)
and takes the funds, so the credit is held at that moment, as it is when a `lost` closing is the first word of it.

THE ORDER OF EVENTS is not guaranteed. A `closed` that beats its `created` is HELD (it cannot name a dispute we have not recorded) and applied by
webhooks.reprocess_held when the `created` lands. A second `created` for a dispute we already hold, or a second `closed`, changes nothing: the money is keyed on
the dispute id (provider_ref `dp_...:hold`, `:won`, `:lost`, unique per kind in the database) as well as on the event id.

A payment made for an invoice moves no wallet money (invoices.py books the revenue), so for one only the row and a notice are written; a person decides.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

import asyncpg

from . import ledger, payments
from .ledger import Line

#: the closed statuses and the outcome each one records
_OUTCOME = {"won": "won", "lost": "lost", "warning_closed": "closed"}


async def _accounts(conn: asyncpg.Connection, tenant_id: str, currency: str) -> tuple[dict[str, str], int]:
    """The wallet lock and the accounts, plus the `disputes` account, created the first time a tenant has a dispute (the other five exist already)."""
    accounts, available = await ledger.lock_wallet(conn, tenant_id, currency)
    if "disputes" not in accounts:
        await conn.execute("insert into billing_account (tenant_id, kind, currency) values ($1::uuid, 'disputes', $2) on conflict (tenant_id, kind, currency) do nothing",
                           tenant_id, currency)
        accounts["disputes"] = str(await conn.fetchval("select id from billing_account where tenant_id = $1::uuid and kind = 'disputes' and currency = $2", tenant_id, currency))
    return accounts, available


async def _hold(conn: asyncpg.Connection, tenant_id: str, dispute_id: str, amount: int, currency: str, at: datetime | None) -> tuple[int, int]:
    """Takes what the wallet still holds, up to the disputed amount, out of reach: (held, shortfall)."""
    accounts, available = await _accounts(conn, tenant_id, currency)
    held = min(amount, available)
    if held > 0:
        ref = "%s:hold" % dispute_id
        await ledger.post(conn, tenant_id, kind="dispute_hold", currency=currency, accounts=accounts, key=ref,
                          req_hash=ledger.request_hash("dispute_hold", provider_ref=ref, amount_minor=held, currency=currency),
                          actor="payment provider", reason="dispute %s opened" % dispute_id, provider_ref=ref, at=at,
                          lines=[Line("wallet", held), Line("disputes", -held)])
    return held, amount - held


async def _escalate(conn: asyncpg.Connection, tenant_id: str, row: Mapping[str, Any], status: str, at: datetime | None) -> tuple[int, int] | None:
    """An open inquiry that is now a chargeback: the funds are gone from our balance, so the credit is held. None when there is nothing of that to do."""
    if row["outcome"] is not None or not row["status"].startswith("warning") or status.startswith("warning"):
        return None
    dispute_id, amount, currency = row["provider_dispute_id"], int(row["amount_minor"]), row["currency"].strip()
    held = shortfall = 0
    if await conn.fetchval("select purpose from billing_payment where tenant_id = $1::uuid and id = $2::uuid", tenant_id, str(row["payment_id"])) == "topup":
        held, shortfall = await _hold(conn, tenant_id, dispute_id, amount, currency, at)
    await conn.execute("update billing_dispute set status = $3, held_minor = $4, shortfall_minor = $5 where tenant_id = $1::uuid and provider_dispute_id = $2",
                       tenant_id, dispute_id, status, held, shortfall)
    await payments.notify(conn, tenant_id, "dispute_opened", "%s:funds" % dispute_id,
                          "The inquiry %s became a chargeback of %s; %s held from the wallet%s." % (
                              dispute_id, payments.said_money(amount, currency), payments.said_money(held, currency),
                              (", %s already spent" % payments.said_money(shortfall, currency)) if shortfall else ""))
    return held, shortfall


def _fields(dispute: Mapping[str, Any]) -> tuple[str, int, str, str]:
    """(dispute id, amount, currency, status), checked once. A body that is missing one is malformed: KeyError, TypeError or ValueError, which the receiver dead-letters."""
    dispute_id, amount, status = dispute["id"], dispute["amount"], dispute["status"]
    if not isinstance(dispute_id, str) or not dispute_id.startswith("dp_") or not isinstance(status, str) or not status:
        raise ValueError("not a dispute")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise ValueError("a dispute amount is a positive integer in minor units")
    return dispute_id, amount, str(dispute["currency"]).upper(), status


async def apply_created(conn: asyncpg.Connection, tenant_id: str, dispute: Mapping[str, Any], at: datetime | None = None) -> tuple[str, str]:
    """A charge.dispute.created event. Returns (status, detail): processed, ignored or held."""
    dispute_id, amount, currency, status = _fields(dispute)
    intent_id = dispute.get("payment_intent")
    if not intent_id:
        return "ignored", "the dispute names no payment intent"
    pay = await conn.fetchrow("select * from billing_payment where tenant_id = $1::uuid and provider_payment_id = $2 for update", tenant_id, intent_id)
    if pay is None or pay["status"] != "succeeded":
        return "held", "the dispute arrived before its payment was recorded as succeeded"
    if pay["currency"].strip() != currency:
        return "held", "the dispute is in %s and the payment in %s" % (currency, pay["currency"].strip())
    if pay["purpose"] == "topup" and amount > pay["credited_minor"]:
        return "held", "the dispute is for %d and only %d of the payment is credited so far" % (amount, pay["credited_minor"])
    recorded = await conn.fetchrow("select * from billing_dispute where tenant_id = $1::uuid and provider_dispute_id = $2 for update", tenant_id, dispute_id)
    if recorded is not None:
        moved = await _escalate(conn, tenant_id, recorded, status, at)
        if moved is None:
            return "ignored", "dispute %s is already recorded" % dispute_id
        return "processed", "%s is now a chargeback: held %d" % (dispute_id, moved[0])
    held = shortfall = 0
    if not status.startswith("warning") and pay["purpose"] == "topup":
        held, shortfall = await _hold(conn, tenant_id, dispute_id, amount, currency, at)
    await conn.execute(
        """insert into billing_dispute (tenant_id, provider_dispute_id, payment_id, provider_payment_id, amount_minor, currency, reason, status, held_minor, shortfall_minor)
           values ($1::uuid, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10)""",
        tenant_id, dispute_id, str(pay["id"]), intent_id, amount, currency, str(dispute.get("reason") or "")[:200] or None, status, held, shortfall)
    await payments.notify(conn, tenant_id, "dispute_opened", dispute_id,
                          "A dispute of %s was opened on payment %s (%s); %s held from the wallet%s." % (
                              payments.said_money(amount, currency), intent_id, status, payments.said_money(held, currency),
                              (", %s already spent" % payments.said_money(shortfall, currency)) if shortfall else ""))
    return "processed", "opened %s: held %d of %d %s%s" % (dispute_id, held, amount, currency, (" (shortfall %d)" % shortfall) if shortfall else "")


async def apply_changed(conn: asyncpg.Connection, tenant_id: str, dispute: Mapping[str, Any], at: datetime | None = None) -> tuple[str, str]:
    """A charge.dispute.updated or funds_withdrawn event: only an inquiry becoming a chargeback moves money. Returns (status, detail)."""
    dispute_id, _, _, status = _fields(dispute)
    if status.startswith("warning") or status in _OUTCOME:
        return "ignored", "dispute %s is %s" % (dispute_id, status)
    row = await conn.fetchrow("select * from billing_dispute where tenant_id = $1::uuid and provider_dispute_id = $2 for update", tenant_id, dispute_id)
    if row is None:
        # its opening may still say it is only an inquiry, so this waits for that
        return "held", "dispute %s changed before its opening was recorded" % dispute_id
    moved = await _escalate(conn, tenant_id, row, status, at)
    if moved is None:
        return "ignored", "dispute %s is already a chargeback or closed" % dispute_id
    return "processed", "%s is now a chargeback: held %d" % (dispute_id, moved[0])


async def apply_closed(conn: asyncpg.Connection, tenant_id: str, dispute: Mapping[str, Any], at: datetime | None = None) -> tuple[str, str]:
    """A charge.dispute.closed event. Returns (status, detail): processed, ignored or held."""
    dispute_id, amount, currency, status = _fields(dispute)
    if status not in _OUTCOME:
        raise ValueError("a closed dispute is won, lost or warning_closed, not %s" % status)
    row = await conn.fetchrow("select * from billing_dispute where tenant_id = $1::uuid and provider_dispute_id = $2 for update", tenant_id, dispute_id)
    if row is None:
        return "held", "dispute %s closed before its opening was recorded" % dispute_id
    if row["outcome"] is not None:
        return "ignored", "dispute %s is already closed as %s" % (dispute_id, row["outcome"])
    held = int(row["held_minor"])
    outcome = _OUTCOME[status]
    if outcome == "lost":
        moved = await _escalate(conn, tenant_id, row, "needs_response", at)
        if moved is not None:
            held = moved[0]
    if held > 0 and outcome in ("won", "lost"):
        accounts, _ = await _accounts(conn, tenant_id, currency)
        ref = "%s:%s" % (dispute_id, outcome)
        other = Line("wallet", -held) if outcome == "won" else Line("provider_clearing", -held)
        await ledger.post(conn, tenant_id, kind="dispute_%s" % outcome, currency=currency, accounts=accounts, key=ref,
                          req_hash=ledger.request_hash("dispute_" + outcome, provider_ref=ref, amount_minor=held, currency=currency),
                          actor="payment provider", reason="dispute %s %s" % (dispute_id, outcome), provider_ref=ref, at=at,
                          lines=[Line("disputes", held), other])
    await conn.execute("update billing_dispute set status = $3, outcome = $4, closed_at = coalesce($5::timestamptz, now()) where tenant_id = $1::uuid and provider_dispute_id = $2",
                       tenant_id, dispute_id, status, outcome, at)
    if outcome == "lost":
        await payments.notify(conn, tenant_id, "dispute_lost", dispute_id, "Dispute %s was lost: %s written off." % (dispute_id, payments.said_money(held, currency)))
    return "processed", "closed %s as %s (%d %s %s)" % (dispute_id, outcome, held, currency, "returned to the wallet" if outcome == "won" else "written off" if outcome == "lost" else "nothing moved")
