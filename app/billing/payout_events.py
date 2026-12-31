"""Stripe Connect's events applied to rep payouts (payouts.py, migrations/064_payout_events.sql and 065_payout_bank_problem.sql). webhooks.py verifies, routes and records each event; this says what it changes.

  transfer.reversed  money came back from a transfer: that much is owed to the rep again. Stripe sends the running total, so a repeat or an older event changes nothing.
  account.updated    whether the rep finished Stripe's onboarding. Kept with the event's own time, because events arrive in no promised order.
  payout.failed      the rep's bank refused Stripe's payment to it. The money is in their Stripe balance, so nothing is owed by us: a person is told, and the
                     payout listing says so beside the rep.
  payout.paid        a later payment reached the bank, so the listing stops saying it.

These rows are an admin's to write (row level security, 054), so the signed event acts as one for this transaction only.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Mapping

import asyncpg

from . import payments
from .stripe_connect import classify_event

TYPES = ("transfer.reversed", "account.updated", "payout.failed", "payout.paid")

ALL_BACK = "the transfer was reversed, so the money is still owed"


def _uuid_or_none(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


async def find_tenants(conn: asyncpg.Connection, event_type: str, obj: Mapping[str, Any], account: str | None) -> list[asyncpg.Record]:
    """The rows of ours an event is about, read as billing_router. A transfer is ours by its id, or by the payout id we put on it (the event can beat our own note of the id)."""
    if event_type == "transfer.reversed":
        rows = await conn.fetch("select tenant_id from commission_payout where transfer_id = $1", obj.get("id"))
        payout = _uuid_or_none((obj.get("metadata") or {}).get("payout_id"))
        return rows or (await conn.fetch("select tenant_id from commission_payout where id = $1::uuid", payout) if payout else [])
    named = obj.get("id") if event_type == "account.updated" else account
    return await conn.fetch("select tenant_id from commission_payout_account where provider_account = $1", named)


async def apply(conn: asyncpg.Connection, tenant_id: str, event: Mapping[str, Any], at: datetime) -> tuple[str, str]:
    """One Connect event, inside the webhook's transaction and savepoint. Returns (status, detail) as webhooks._dispatch does."""
    await conn.execute("select set_config('app.role', 'admin', true)")
    try:
        obj = event["data"]["object"]
        if event["type"] == "transfer.reversed":
            return await _reversed(conn, obj)
        if event["type"] == "account.updated":
            return await _account(conn, event, at)
        if event["type"] == "payout.paid":
            return await _bank_paid(conn, event, at)
        return await _bank_refused(conn, tenant_id, event, at)
    finally:
        if not conn.is_closed() and conn.is_in_transaction():
            try:
                await conn.execute("select set_config('app.role', '', true)")
            except asyncpg.InFailedSQLTransactionError:
                pass  # the savepoint is being rolled back, which undoes the role with it


async def _reversed(conn: asyncpg.Connection, obj: Mapping[str, Any]) -> tuple[str, str]:
    back = int(obj["amount_reversed"])
    row = await conn.fetchrow("select id, amount_minor, reversed_minor, currency from commission_payout where transfer_id = $1 or id = $2::uuid for update",
                              obj["id"], _uuid_or_none((obj.get("metadata") or {}).get("payout_id")))
    if row is None:
        return "held", "no payout of ours has this transfer yet"
    back = min(back, row["amount_minor"])
    if back <= row["reversed_minor"]:
        return "ignored", "already recorded"
    whole = back == row["amount_minor"]
    problem = ALL_BACK if whole else "%d of %d minor units of %s were taken back, so that part is owed again" % (back, row["amount_minor"], row["currency"].strip())
    await conn.execute("update commission_payout set reversed_minor = $2, status = $3, problem = $4, transfer_id = $5 where id = $1",
                       row["id"], back, "failed" if whole else "paid", problem, obj["id"])
    return "processed", problem


async def _account(conn: asyncpg.Connection, event: Mapping[str, Any], at: datetime) -> tuple[str, str]:
    said = classify_event(dict(event))
    ready = said is not None and said.kind == "account_ready"
    moved = await conn.fetchrow("update commission_payout_account set ready = $2, ready_as_of = $3 where provider_account = $1 and (ready_as_of is null or ready_as_of <= $3) returning rep_user_id",
                                said.object_id, ready, at)
    if moved is None:
        return "ignored", "an older account event"
    return "processed", "the rep's account can be paid out" if ready else "the rep's account cannot be paid out yet"


async def _bank(conn: asyncpg.Connection, account: str, problem: str | None, at: datetime) -> bool:
    """Keep what the bank last said. False when a later event has already been applied."""
    return await conn.fetchval("update commission_payout_account set bank_problem = $2, bank_as_of = $3 where provider_account = $1 and (bank_as_of is null or bank_as_of <= $3) returning true",
                               account, problem, at) is True


async def _bank_paid(conn: asyncpg.Connection, event: Mapping[str, Any], at: datetime) -> tuple[str, str]:
    if not await _bank(conn, event.get("account"), None, at):
        return "ignored", "an older bank event, or no rep has this account"
    return "processed", "a payment reached the rep's bank"


async def _bank_refused(conn: asyncpg.Connection, tenant_id: str, event: Mapping[str, Any], at: datetime) -> tuple[str, str]:
    said = classify_event(dict(event))
    rep = await conn.fetchval("select rep_user_id from commission_payout_account where provider_account = $1", said.account)
    if rep is None:
        return "held", "no rep has this account yet"
    message = "A sales rep's bank refused a Stripe payout (%s). The money is in their Stripe balance; they correct their bank details on Stripe." % said.failure_code
    if not await _bank(conn, said.account, message, at):
        return "ignored", "an older bank event"
    await payments.notify(conn, tenant_id, "rep_payout_problem", str(rep), message)
    return "processed", message
