"""Paying sales reps the commission they have earned, through Stripe Connect (stripe_connect.py, migrations/054_commission_payouts.sql).

What a rep is owed in one currency is their commission rows (accruals less reversals) less the payouts that have not failed. A payout is written down as `sending` before
Stripe is asked, and the transfer's idempotency key is the payout's own id, so sending the same request again settles the same row and can never pay twice. A refusal is
`failed` and the money stays owed. No answer is `unknown`: it stays counted until the same request is sent again and Stripe says which it was.
"""
from __future__ import annotations

import asyncpg

from app.billing.errors import IdempotencyConflict
from app.billing.provider import CardDeclined, ProviderError, RequestRejected

OWED_SQL = """
select c.rep_user_id, c.currency, c.earned - coalesce(p.paid, 0) as owed_minor, a.provider_account
  from (select rep_user_id, currency, sum(amount_minor)::bigint as earned from commission group by 1, 2) c
  left join (select rep_user_id, currency, sum(amount_minor)::bigint as paid from commission_payout where status <> 'failed' group by 1, 2) p
    on p.rep_user_id = c.rep_user_id and p.currency = c.currency
  left join commission_payout_account a on a.rep_user_id = c.rep_user_id
"""


def _payout(row: asyncpg.Record, *, replayed: bool = False) -> dict:
    return {"id": str(row["id"]), "rep_user_id": str(row["rep_user_id"]), "currency": row["currency"].strip(), "amount_minor": row["amount_minor"], "status": row["status"],
            "transfer_id": row["transfer_id"], "problem": row["problem"], "created_at": row["created_at"].isoformat(), "replayed": replayed}


async def overview(db, tenant_id: str) -> dict:
    """What the caller may see: what is owed to each rep and the payouts made. A rep sees only their own."""
    async with db.tenant(tenant_id) as conn:
        owed = await conn.fetch(OWED_SQL + " order by c.rep_user_id, c.currency")
        payouts = await conn.fetch("select * from commission_payout order by created_at, id")
    return {"owed": [{"rep_user_id": str(r["rep_user_id"]), "currency": r["currency"].strip(), "owed_minor": r["owed_minor"], "has_account": r["provider_account"] is not None} for r in owed],
            "payouts": [_payout(r) for r in payouts]}


async def open_account(db, provider, tenant_id: str, rep_user_id: str, *, email: str, country: str, return_url: str) -> dict:
    """The rep's Stripe account (made once) and a fresh link to Stripe's own page where they give their bank details."""
    async with db.tenant(tenant_id) as conn:
        if await conn.fetchval("select role from portal_user where id = $1::uuid", rep_user_id) != "sales_rep":
            raise ValueError("that is not one of your sales reps")
        account = await conn.fetchval("select provider_account from commission_payout_account where rep_user_id = $1::uuid", rep_user_id)
    if account is None:
        made = await provider.create_connected_account(email=email, country=country, metadata={"tenant_id": tenant_id, "rep_user_id": rep_user_id},
                                                       idempotency_key="rep-account-%s" % rep_user_id)
        async with db.tenant(tenant_id) as conn:
            await conn.execute("insert into commission_payout_account (tenant_id, rep_user_id, provider_account) values ($1::uuid, $2::uuid, $3) on conflict do nothing",
                               tenant_id, rep_user_id, made.id)
            account = await conn.fetchval("select provider_account from commission_payout_account where rep_user_id = $1::uuid", rep_user_id)
    link = await provider.create_account_link(account_id=account, refresh_url=return_url, return_url=return_url)
    return {"rep_user_id": rep_user_id, "account": account, "onboarding_url": link.url, "expires_at": link.expires_at}


async def pay(db, provider, tenant_id: str, rep_user_id: str, currency: str, *, key: str) -> dict:
    """Send a rep everything owed to them in `currency`. The same `key` again settles or repeats the answer of the first call."""
    currency = currency.upper()
    async with db.tenant(tenant_id) as conn:
        # one payout at a time per rep and currency, so two requests cannot both pay the same balance
        await conn.execute("select pg_advisory_xact_lock(hashtext($1))", "payout|%s|%s|%s" % (tenant_id, rep_user_id, currency))
        row = await conn.fetchrow("select * from commission_payout where idempotency_key = $1", key)
        if row is not None and (str(row["rep_user_id"]) != rep_user_id or row["currency"].strip() != currency):
            raise IdempotencyConflict(key)
        if row is not None and row["status"] in ("paid", "failed"):
            return _payout(row, replayed=True)
        account = await conn.fetchval("select provider_account from commission_payout_account where rep_user_id = $1::uuid", rep_user_id)
        if row is None:
            owed = await conn.fetchval("select owed_minor from (" + OWED_SQL + ") o where rep_user_id = $1::uuid and currency = $2", rep_user_id, currency)
            if not owed or owed <= 0:
                raise ValueError("nothing is owed to this rep in %s" % currency)
            if account is None:
                raise ValueError("this rep has no payout account yet")
            row = await conn.fetchrow("insert into commission_payout (tenant_id, rep_user_id, currency, amount_minor, idempotency_key) values ($1::uuid, $2::uuid, $3, $4, $5) returning *",
                                      tenant_id, rep_user_id, currency, owed, key)
    status, transfer, problem = "paid", None, None
    try:
        sent = await provider.create_transfer(amount_minor=row["amount_minor"], currency=currency, destination=account, idempotency_key="commission-payout-%s" % row["id"],
                                              metadata={"tenant_id": tenant_id, "rep_user_id": rep_user_id, "payout_id": str(row["id"])})
        transfer = sent.id
    except (RequestRejected, CardDeclined) as exc:
        status, problem = "failed", str(exc)[:300]
    except ProviderError as exc:
        status, problem = "unknown", str(exc)[:300]
    async with db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("update commission_payout set status = $2, transfer_id = $3, problem = $4 where id = $1 returning *", row["id"], status, transfer, problem)
    return _payout(row)
