"""The SMS pieces joined to the product: the gate reads and writes Postgres, the clock sends the outbox, and what the SMSC says comes back in.

`tendlc.Registry` decides and `dispatch.Dispatcher` sends; both stay free of the database. This module loads the registry for one tenant, keeps the
outbox, claims what is due, and writes down what happened.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Mapping

from app.billing import wallet

from . import dispatch, segments, smpp, tendlc

log = logging.getLogger("hub")

#: The most texts one pass of the clock takes from the outbox.
BATCH = 100
#: A row claimed longer ago than this was claimed by a process that stopped. Whether it left is not known, so it is never sent again by itself.
STALE_CLAIM = timedelta(minutes=10)
#: An automatic answer to STOP or HELP. It goes even to a number that just opted out, which the carriers expect of the confirmation.
AUTO = "auto:"
#: The wallet price a tenant is charged by, per segment. A tenant with no price for it is not charged.
BILLED = "sms_segment"


class Refused(Exception):
    """The gate said no. `reason` is its word for why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class KeyTaken(Exception):
    """The send key already stands for a different text."""


REASONS = {
    "number_not_owned": "That sending number is not linked to a campaign of this account.",
    "campaign_not_approved": "The campaign of that number is not approved yet.",
    "brand_not_verified": "The brand of that number is not verified yet.",
    "opted_out": "That person replied STOP to this number.",
    "no_opt_in": "No opt-in is recorded for that person on this campaign.",
    "no_recipient_time_zone": "A marketing text needs the recipient's time zone on their opt-in.",
    "quiet_hours": "A marketing text is not sent before 8 a.m. or after 9 p.m. where the recipient is.",
    "daily_cap": "The brand's daily segment limit would be passed.",
    "insufficient_funds": "The prepaid balance does not cover this text.",
}


async def load_registry(conn, tenant_id: str, now: datetime) -> tendlc.Registry:
    registry = tendlc.Registry()
    for r in await conn.fetch("select * from sms_brand where tenant_id = $1::uuid", tenant_id):
        registry.brands[(tenant_id, r["brand_id"])] = tendlc.Brand(
            tenant_id, r["brand_id"], tendlc.BrandType(r["type"]), r["tax_id"], tendlc.Status(r["status"]), r["standard_daily_cap"])
    for r in await conn.fetch("select * from sms_campaign where tenant_id = $1::uuid", tenant_id):
        registry.campaigns[(tenant_id, r["campaign_id"])] = tendlc.Campaign(
            tenant_id, r["campaign_id"], r["brand_id"], r["use_case"], r["marketing"], r["opt_out_reply"], r["help_reply"], tendlc.Status(r["status"]))
    for r in await conn.fetch("select e164, campaign_id from sms_number where tenant_id = $1::uuid", tenant_id):
        registry.numbers[r["e164"]] = (tenant_id, r["campaign_id"])
    for r in await conn.fetch("select campaign_id, recipient, recorded_at from sms_opt_in where tenant_id = $1::uuid", tenant_id):
        registry.opt_ins[(tenant_id, r["campaign_id"], r["recipient"])] = r["recorded_at"]
    for r in await conn.fetch("select from_number, recipient from sms_opt_out where tenant_id = $1::uuid", tenant_id):
        registry.opt_outs.add((tenant_id, r["from_number"], r["recipient"]))
    # what counts against today's cap: everything queued or gone today that was not refused
    day = now.astimezone(timezone.utc).date()
    for r in await conn.fetch(
        "select c.brand_id, sum(m.segments) as used from sms_message m "
        "join sms_number n on n.e164 = m.from_number and n.tenant_id = m.tenant_id "
        "join sms_campaign c on c.tenant_id = n.tenant_id and c.campaign_id = n.campaign_id "
        "where m.tenant_id = $1::uuid and m.to_number like '+1%' and m.state <> 'dead' and (m.created_at at time zone 'utc')::date = $2 group by c.brand_id",
        tenant_id, day,
    ):
        registry.used[(tenant_id, r["brand_id"], day.isoformat())] = int(r["used"])
    return registry


async def queue(conn, tenant_id: str, key: str, from_number: str, to_number: str, text: str, now: datetime) -> dict:
    """Put one text in the outbox, once. A key already there is answered with what became of it, and the gate is not asked again. The key stands for
    one text: the same key with other words or numbers is refused, or that text would be dropped with nobody told."""
    earlier = await conn.fetchrow("select state, segments, from_number, to_number, body from sms_message where tenant_id = $1::uuid and key = $2",
                                  tenant_id, key)
    if earlier is not None:
        if (earlier["from_number"], earlier["to_number"], earlier["body"]) != (from_number, to_number, text):
            raise KeyTaken
        return {"key": key, "state": earlier["state"], "segments": earlier["segments"], "already": True}
    registry = await load_registry(conn, tenant_id, now)
    owner = registry.numbers.get(from_number)
    zone = None
    if owner:
        zone = await conn.fetchval("select time_zone from sms_opt_in where tenant_id = $1::uuid and campaign_id = $2 and recipient = $3",
                                   tenant_id, owner[1], to_number)
    decision = registry.check_send(tenant_id, from_number, to_number, text, now=now, recipient_tz=zone)
    if not decision:
        raise Refused(decision.reason)
    charged, currency = await charge(conn, tenant_id, key, decision.segments)
    await conn.execute(
        "insert into sms_message (tenant_id, key, from_number, to_number, body, segments, charged_minor, charged_currency) "
        "values ($1::uuid, $2, $3, $4, $5, $6, $7, $8) on conflict do nothing",
        tenant_id, key, from_number, to_number, text, decision.segments, charged, currency)
    return {"key": key, "state": "queued", "segments": decision.segments, "already": False}


async def charge(conn, tenant_id: str, key: str, count: int) -> tuple[int, str | None]:
    """Take the price of `count` segments from the tenant's wallet, in the transaction that queues the text."""
    currency = await conn.fetchval("select currency from billing_usage_price where tenant_id = $1::uuid and event_type = $2 order by currency limit 1",
                                   tenant_id, BILLED)
    if currency is None:
        return 0, None
    currency = currency.strip()
    outcome = await wallet.debit_usage(conn, tenant_id, event_type=BILLED, quantity=count, currency=currency, key="sms:%s" % key, actor="texting")
    if not outcome.ok:
        raise Refused("insufficient_funds")
    return outcome.amount_minor, currency


# ---------------------------------------------------------------- sending

def providers_from_env(env: Mapping[str, str] | None = None) -> list[dispatch.SmppProvider]:
    """SMPP_HOST, SMPP_PORT, SMPP_SYSTEM_ID and SMPP_PASSWORD name the aggregator link; a second one for failover is the same with SMPP2_."""
    env = os.environ if env is None else env
    found = []
    for prefix, default_name in (("SMPP", "primary"), ("SMPP2", "secondary")):
        if not env.get(prefix + "_HOST"):
            continue
        client = smpp.SmppClient(env[prefix + "_HOST"], int(env.get(prefix + "_PORT", "2775")), env[prefix + "_SYSTEM_ID"], env[prefix + "_PASSWORD"])
        rate = float(env.get(prefix + "_MPS", "10"))
        found.append(dispatch.SmppProvider(env.get(prefix + "_NAME", default_name), client, int(env.get(prefix + "_COST_MINOR", "0")), rate, max(1, int(rate))))
    return found


class Gateway:
    """The links to the SMSCs and one pass over the outbox. One lives per process: an SMPP session is not shared between two senders."""

    def __init__(self, db, providers: list, *, accounts=None, clock=time.monotonic):
        """`db` is the worker pool that reads every tenant's outbox; `accounts` is the request pool, which owns the wallet."""
        self.db, self.providers, self._clock = db, providers, clock
        self.accounts = accounts
        self.dispatcher = dispatch.Dispatcher(providers, clock=clock)
        self._lock = asyncio.Lock()

    async def run(self) -> int:
        """Read what the SMSCs have said, send what is due, then read the answers. Returns how many texts reached a provider.
        Reading first means the answer to a STOP leaves in the same pass."""
        async with self._lock:
            for provider in self.providers:
                await self._listen(provider)
            sent = await self._send_due()
            for provider in self.providers:
                await self._listen(provider)
            return sent

    async def close(self) -> None:
        for provider in self.providers:
            await asyncio.to_thread(provider.client.unbind)

    async def _claim(self) -> list:
        async with self.db.unscoped() as conn:
            await conn.execute(
                "update sms_message set state = 'unknown', detail = 'the sender stopped while sending it' where state = 'sending' and sent_at < now() - $1::interval",
                STALE_CLAIM)
            return await conn.fetch(
                "update sms_message set state = 'sending', sent_at = now() where (tenant_id, key) in "
                "(select tenant_id, key from sms_message where state = 'queued' and not_before <= now() order by not_before, created_at limit $1 for update skip locked) "
                "returning *, exists (select 1 from sms_opt_out o where o.tenant_id = sms_message.tenant_id and o.from_number = sms_message.from_number "
                "and o.recipient = sms_message.to_number) as stopped",
                BATCH)

    async def _send_due(self) -> int:
        rows = await self._claim()
        self.dispatcher.clear()
        claimed = []
        for r in rows:
            tenant = str(r["tenant_id"])
            # STOP may have arrived after the text was queued
            if r["stopped"] and not r["key"].startswith(AUTO):
                await self._write(tenant, r["key"], state="dead", detail="opted_out")
                await self._refund(r, "the person replied STOP before it left")
                continue
            message = dispatch.Message("%s:%s" % (tenant, r["key"]), tenant, r["from_number"], r["to_number"], r["body"], attempts=r["attempts"])
            self.dispatcher.enqueue(message)
            claimed.append((tenant, r["key"], message, r))
        if not claimed:
            return 0
        sent = await asyncio.to_thread(self.dispatcher.run_once)
        for tenant, key, message, row in claimed:
            await self._write(
                tenant, key, state=message.state, attempts=message.attempts, provider=message.provider, part_ids=list(message.part_ids),
                detail=message.detail, cost_minor=message.cost_minor, wait=max(0.0, message.not_before - self._clock()) if message.state == "queued" else 0.0)
            if message.state == "dead" and not message.part_ids:
                await self._refund(row, message.detail or "it was never accepted by a carrier")
        return sent

    async def _refund(self, row, why: str) -> None:
        if not row["charged_minor"] or self.accounts is None:
            return
        tenant = str(row["tenant_id"])
        async with self.accounts.tenant(tenant) as conn:
            await wallet.refund_usage(conn, tenant, amount_minor=row["charged_minor"], currency=row["charged_currency"], key="sms-refund:%s" % row["key"],
                                      actor="texting", reason=why[:200])

    async def _write(self, tenant: str, key: str, *, state: str, detail: str = "", attempts: int = 0, provider: str | None = None,
                     part_ids: list | None = None, cost_minor: int = 0, wait: float = 0.0) -> None:
        async with self.db.unscoped() as conn:
            await conn.execute(
                "update sms_message set state = $3, detail = $4, attempts = $5, provider = $6, part_ids = $7, cost_minor = $8, "
                "not_before = now() + make_interval(secs => $9) where tenant_id = $1::uuid and key = $2",
                tenant, key, state, detail, attempts, provider, part_ids or [], cost_minor, wait)

    async def _listen(self, provider) -> None:
        client = provider.client

        def read() -> list:
            if not client.bound:
                client.close()
                client.bind()
            return client.receive()

        try:
            events = await asyncio.to_thread(read)
        except (smpp.SmppError, OSError, TimeoutError) as exc:
            client.close()
            log.warning("the SMSC link could not be read", extra={"event": "smsc_unreachable", "provider": provider.name, "error": type(exc).__name__})
            return
        for event in events:
            if isinstance(event, smpp.Receipt):
                await self._receipt(provider.name, event)
            else:
                await self._inbound(event)

    async def _receipt(self, provider: str, receipt: smpp.Receipt) -> None:
        async with self.db.unscoped() as conn:
            r = await conn.fetchrow(
                "select * from sms_message where provider = $1 and state = 'sent' and exists "
                "(select 1 from unnest(part_ids) p where ltrim(lower(p), '0') = ltrim(lower($2), '0')) order by sent_at desc limit 1 for update",
                provider, receipt.message_id)
            if r is None:
                return
            message = dispatch.Message("receipt", str(r["tenant_id"]), r["from_number"], r["to_number"], r["body"], state=r["state"],
                                       provider=provider, part_ids=tuple(r["part_ids"]), delivered_ids=set(r["delivered_ids"]), detail=r["detail"])
            self.dispatcher.adopt(message)
            self.dispatcher.on_receipt(provider, receipt)
            await conn.execute("update sms_message set state = $3, delivered_ids = $4, detail = $5 where tenant_id = $1 and key = $2",
                               r["tenant_id"], r["key"], message.state, sorted(message.delivered_ids), message.detail)

    async def _inbound(self, inbound: smpp.Inbound) -> None:
        now = datetime.now(timezone.utc)
        async with self.db.unscoped() as conn:
            tenant_id = await conn.fetchval("select tenant_id from sms_number where e164 = $1", inbound.destination)
            if tenant_id is None:
                log.warning("a text came to a number no account holds", extra={"event": "sms_unowned_inbound"})
                return
            tenant = str(tenant_id)
            registry = await load_registry(conn, tenant, now)
            reply = registry.handle_inbound(tenant, inbound.destination, inbound.source, inbound.text)
            row = await conn.fetchval("insert into sms_inbound (tenant_id, from_number, to_number, body) values ($1::uuid, $2, $3, $4) returning id",
                                      tenant, inbound.source, inbound.destination, inbound.text)
            if (tenant, inbound.destination, inbound.source) in registry.opt_outs:
                await conn.execute("insert into sms_opt_out (tenant_id, from_number, recipient) values ($1::uuid, $2, $3) on conflict do nothing",
                                   tenant, inbound.destination, inbound.source)
            else:
                await conn.execute("delete from sms_opt_out where tenant_id = $1::uuid and from_number = $2 and recipient = $3",
                                   tenant, inbound.destination, inbound.source)
            if reply:
                await conn.execute(
                    "insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values ($1::uuid, $2, $3, $4, $5, $6) on conflict do nothing",
                    tenant, "%s%d" % (AUTO, row), inbound.destination, inbound.source, reply, segments.count(reply))
