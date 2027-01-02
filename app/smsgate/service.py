"""The SMS pieces joined to the product: the gate reads and writes Postgres, the clock sends the outbox, and what the SMSC says comes back in.

`tendlc.Registry` decides and `dispatch.Dispatcher` sends; both stay free of the database. This module loads the registry for one tenant, keeps the
outbox, claims what is due, and writes down what happened.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Mapping
from zoneinfo import ZoneInfo

import asyncpg

from app import outside
from app.billing import wallet

from . import dispatch, segments, smpp, tendlc

log = logging.getLogger("hub")

#: The most texts one pass of the clock takes from the outbox.
BATCH = 100
#: Texts claimed at once. A restart leaves only these in doubt; the others of the pass stay queued.
CHUNK = 10
#: A row claimed longer ago than this was claimed by a process that stopped. Whether it left is not known, so it is never sent again by itself.
STALE_CLAIM = timedelta(minutes=10)
#: A text no provider has taken is kept this long, over a provider outage, and then given up as not sent: an old reminder does more harm than none.
HOLD = timedelta(hours=12)
def refund_reason(detail: str) -> str:
    """The words a refund is booked with, from the row alone: the same on every try, since the ledger refuses one key sent with other words."""
    if detail == "held_too_long":
        return "it could not be sent in time"
    if detail in ("opted_out", "asked_to_stop", "agreement_removed", "campaign_not_approved", ERASED):
        return "it was not allowed to be sent any more"
    return (detail or "it was never accepted by a carrier")[:200]


#: An automatic answer to STOP or HELP. It goes even to a number that just opted out, which the carriers expect of the confirmation.
AUTO = "auto:"
#: What stands where the number of a person who asked to be erased was.
ERASED = "erased"


async def erase(conn, recipient: str) -> dict[str, int]:
    """Wipe what is held about a person who was texted: the words sent to them and back, and their agreements. A stop stays, so they are not texted again."""
    await conn.execute("update sms_message set state = 'dead', detail = $2, refund_due = coalesce(charged_minor, 0) > 0 where to_number = $1 and state = 'queued'",
                       recipient, ERASED)
    texts = await conn.fetch("update sms_message set body = '(erased)', to_number = $2 where to_number = $1 returning 1", recipient, ERASED)
    replies = await conn.fetch("delete from sms_inbound where from_number = $1 returning 1", recipient)
    agreements = await conn.fetch("delete from sms_opt_in where recipient = $1 returning 1", recipient)
    return {"texts": len(texts), "replies": len(replies), "agreements": len(agreements)}


#: The wallet price a tenant is charged by, per segment. A tenant with no price for it is not charged.
BILLED = "sms_segment"


async def _said_lately(conn, tenant: str, inbound: smpp.Inbound, body: str) -> bool:
    return await conn.fetchval("select exists (select 1 from sms_inbound where tenant_id = $1::uuid and from_number = $2 and to_number = $3 and body = $4 "
                               "and received_at > now() - interval '10 minutes')", tenant, inbound.source, inbound.destination, body)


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
    "opted_out": "That person asked to stop: a STOP reply, or a request your team recorded.",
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
    for r in await conn.fetch("select from_number, recipient, campaigns from sms_opt_out where tenant_id = $1::uuid", tenant_id):
        registry.opt_outs.add((tenant_id, r["from_number"], r["recipient"]))
        registry.campaign_stops.update((tenant_id, c, r["recipient"]) for c in r["campaigns"])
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
    # one send at a time for an account: the day's count is read and then added to, and sends at the same moment would each read the same count
    await conn.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))", "sms-queue:" + tenant_id)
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


#: how long a link carries nothing before it is asked whether it is still there
KEEPALIVE_SECONDS = 30.0


def quiet_for(zone: str | None, now: datetime) -> float:
    """Seconds until a marketing text may go to someone in this time zone; 0 when it may go now, or when no zone applies."""
    if not zone:
        return 0.0
    local = now.astimezone(ZoneInfo(zone))
    if tendlc.QUIET_START_HOUR <= local.hour < tendlc.QUIET_END_HOUR:
        return 0.0
    opens = local.replace(hour=tendlc.QUIET_START_HOUR, minute=0, second=0, microsecond=0)
    if local.hour >= tendlc.QUIET_END_HOUR:
        opens += timedelta(days=1)
    return opens.timestamp() - local.timestamp()


class Gateway:
    """The links to the SMSCs and one pass over the outbox. One lives per process: an SMPP session is not shared between two senders."""

    def __init__(self, db, providers: list, *, accounts=None, clock=time.monotonic):
        """`db` is the worker pool that reads every tenant's outbox; `accounts` is the request pool, which owns the wallet."""
        self.db, self.providers, self._clock = db, providers, clock
        self.accounts = accounts
        self.dispatcher = dispatch.Dispatcher(providers, clock=clock)
        self._lock = asyncio.Lock()
        #: what an SMSC delivered that is not stored yet, by provider, in the order it came
        self._held: dict[str, dict] = {}
        for provider in providers:
            client = getattr(provider, "client", None)
            if client is not None:
                # a STOP is acknowledged only once it is stored, so that a database that is down loses none
                client.ack_on_receive = False

    async def run(self) -> int:
        """Read what the SMSCs have said, send what is due, then read the answers. Returns how many texts reached a provider.
        Reading first means the answer to a STOP leaves in the same pass."""
        async with self._lock:
            for provider in self.providers:
                await self._listen(provider)
            # a reply that is not stored yet may be a STOP, so nothing is sent until it is
            unread = any(isinstance(e, smpp.Inbound) for held in self._held.values() for e in held.values())
            sent = 0 if unread else await self._send_due()
            for provider in self.providers:
                await self._listen(provider)
            return sent

    async def close(self) -> None:
        for provider in self.providers:
            await outside.run("smsc", provider.client.unbind)

    async def _claim(self, limit: int = CHUNK) -> list:
        """Give up the texts that are too old, and claim those to be sent now, each with what may have changed since it was queued."""
        async with self.db.unscoped() as conn:
            await conn.execute(
                "update sms_message set state = 'unknown', detail = 'the sender stopped while sending it' where state = 'sending' and sent_at < now() - $1::interval",
                STALE_CLAIM)
            await conn.execute("update sms_message set state = 'dead', detail = 'held_too_long', refund_due = charged_minor > 0 where state = 'queued' and created_at < now() - $1::interval", HOLD)
            rows = await conn.fetch(
                "update sms_message set state = 'sending', sent_at = now() where (tenant_id, key) in "
                "(select tenant_id, key from sms_message where state = 'queued' and not_before <= now() order by not_before, created_at limit $1 for update skip locked) "
                "returning *, "
                "exists (select 1 from sms_opt_out o where o.tenant_id = sms_message.tenant_id and o.recipient = sms_message.to_number "
                "and (o.from_number = sms_message.from_number or exists (select 1 from sms_number n where n.tenant_id = sms_message.tenant_id "
                "and n.e164 = sms_message.from_number and (n.campaign_id = any(o.campaigns) or exists (select 1 from sms_number other "
                "where other.tenant_id = n.tenant_id and other.campaign_id = n.campaign_id and other.e164 = o.from_number))))) as stopped, "
                "exists (select 1 from sms_opt_out o where o.tenant_id = sms_message.tenant_id and o.from_number = '*' and o.recipient = sms_message.to_number) as asked, "
                "exists (select 1 from sms_number n join sms_opt_in i on i.tenant_id = n.tenant_id and i.campaign_id = n.campaign_id "
                "where n.tenant_id = sms_message.tenant_id and n.e164 = sms_message.from_number and i.recipient = sms_message.to_number) as agreed, "
                "(select i.time_zone from sms_number n join sms_campaign c on c.tenant_id = n.tenant_id and c.campaign_id = n.campaign_id "
                "join sms_opt_in i on i.tenant_id = n.tenant_id and i.campaign_id = n.campaign_id "
                "where n.tenant_id = sms_message.tenant_id and n.e164 = sms_message.from_number and i.recipient = sms_message.to_number and c.marketing) as marketing_zone, "
                "exists (select 1 from sms_number n join sms_campaign c on c.tenant_id = n.tenant_id and c.campaign_id = n.campaign_id "
                "join sms_brand b on b.tenant_id = c.tenant_id and b.brand_id = c.brand_id "
                "where n.tenant_id = sms_message.tenant_id and n.e164 = sms_message.from_number and c.status = 'approved' and b.status = 'verified') as approved",
                limit)
        return rows

    async def _send_due(self) -> int:
        """What is due, a few at a time, up to one pass's worth."""
        sent = 0
        for _ in range(BATCH // CHUNK):
            claimed, held, went = await self._send_some()
            sent += went
            if claimed < CHUNK or held:
                break
        return sent

    async def _send_some(self) -> tuple[int, bool, int]:
        """One claim: how many texts it took, whether a provider made any of them wait, and how many went."""
        rows = await self._claim()
        await self._refund_due()
        self.dispatcher.clear()
        claimed = []
        for r in rows:
            tenant = str(r["tenant_id"])
            # a STOP, a recorded request or a removed agreement may have arrived after the text was queued
            why = ERASED if r["to_number"] == ERASED else None
            if not why and not r["key"].startswith(AUTO):
                why = "opted_out" if r["stopped"] else "asked_to_stop" if r["asked"] else None if r["agreed"] else "agreement_removed"
                # suspended or rejected since it was queued: carriers take no more of that campaign's traffic to US numbers
                if why is None and r["to_number"].startswith("+1") and not r["approved"]:
                    why = "campaign_not_approved"
            if why:
                await self._write(tenant, r["key"], state="dead", detail=why)
                await self._refund(r, why)
                continue
            # a text that waited may have waited into the recipient's night
            wait = quiet_for(r["marketing_zone"], datetime.now(timezone.utc))
            if wait and not r["key"].startswith(AUTO):
                await self._write(tenant, r["key"], state="queued", detail="quiet_hours", attempts=r["attempts"], wait=wait)
                continue
            message = dispatch.Message("%s:%s" % (tenant, r["key"]), tenant, r["from_number"], r["to_number"], r["body"], attempts=r["attempts"],
                                       detail="" if r["detail"] == "quiet_hours" else r["detail"])
            if r["partial"]:
                held = json.loads(r["partial"])
                for provider in self.providers:
                    if provider.name == held["provider"] and hasattr(provider, "restore"):
                        provider.restore(message.key, held)
            self.dispatcher.enqueue(message)
            claimed.append((tenant, r["key"], message, r))
        if not claimed:
            return len(rows), False, 0
        sent = await outside.run("smsc", self.dispatcher.run_once)
        for tenant, key, message, row in claimed:
            partial = next(filter(None, (p.held(message.key) for p in self.providers if hasattr(p, "held"))), None)
            await self._write(
                tenant, key, partial=partial, state=message.state, attempts=message.attempts, provider=message.provider, part_ids=list(message.part_ids),
                detail=message.detail, cost_minor=message.cost_minor, wait=max(0.0, message.not_before - self._clock()) if message.state == "queued" else 0.0)
            if message.state == "dead" and not message.part_ids:
                await self._refund(row, message.detail)
        return len(rows), any(message.state == "queued" for _, _, message, _ in claimed), sent

    async def _refund_due(self) -> None:
        """Refunds not made yet: texts given up as too old, and any whose refund failed or whose sender stopped before making it."""
        async with self.db.unscoped() as conn:
            owed = await conn.fetch("select * from sms_message where refund_due order by created_at limit $1", BATCH)
        for row in owed:
            await self._refund(row, row["detail"])

    async def _refund(self, row, detail: str) -> None:
        if not row["charged_minor"] or self.accounts is None:
            return
        tenant = str(row["tenant_id"])
        async with self.db.unscoped() as conn:
            kept = await conn.fetchrow("select segments, coalesce(jsonb_array_length(partial->'parts'), 0) as gone from sms_message where tenant_id = $1 and key = $2",
                                       row["tenant_id"], row["key"])
        # only what no carrier took is given back
        owed = row["charged_minor"] - row["charged_minor"] * min(kept["gone"], kept["segments"]) // max(kept["segments"], 1)
        try:
            async with self.accounts.tenant(tenant) as conn:
                if owed > 0:
                    await wallet.refund_usage(conn, tenant, amount_minor=owed, currency=row["charged_currency"], key="sms-refund:%s" % row["key"],
                                              actor="texting", reason=refund_reason(detail))
        except Exception as exc:  # noqa: BLE001  it stays owed and the next pass tries it again; the others are not held up by it
            log.warning("a text's charge could not be given back yet", extra={"event": "sms_refund_failed", "error": type(exc).__name__})
            return
        async with self.db.unscoped() as conn:
            await conn.execute("update sms_message set refund_due = false where tenant_id = $1 and key = $2", row["tenant_id"], row["key"])

    async def _write(self, tenant: str, key: str, *, state: str, detail: str = "", attempts: int = 0, provider: str | None = None,
                     part_ids: list | None = None, cost_minor: int = 0, wait: float = 0.0, partial: dict | None = None) -> None:
        async with self.db.unscoped() as conn:
            await conn.execute(
                "update sms_message set state = $3, detail = $4, attempts = $5, provider = $6, part_ids = $7, cost_minor = $8, "
                # given up before any carrier took it: the charge is owed back until the refund is made
                "refund_due = $3 = 'dead' and cardinality($7::text[]) = 0 and coalesce(charged_minor, 0) > 0, "
                "not_before = now() + make_interval(secs => $9), "
                # a text still queued or given up keeps what a carrier took of it; any other state has all of it
                "partial = case when $3 in ('queued', 'dead') then coalesce($10::text::jsonb, partial) end where tenant_id = $1::uuid and key = $2",
                tenant, key, state, detail, attempts, provider, part_ids or [], cost_minor, wait, json.dumps(partial) if partial else None)

    async def _listen(self, provider) -> None:
        client = provider.client

        def read() -> list:
            # a network between the two forgets an idle connection without closing it: a link gone quiet is asked to answer before anything is
            # written to it, and one that does not is bound again, so no text is paid for and sent into nothing
            if client.keepalive_due(KEEPALIVE_SECONDS):
                try:
                    client.enquire_link()
                except (smpp.SmppError, OSError, TimeoutError):
                    client.close()
            if not client.bound:
                client.close()
                client.bind()
            return client.receive()

        try:
            events = await outside.run("smsc", read)
        except (smpp.SmppError, OSError, TimeoutError) as exc:
            client.close()
            log.warning("the SMSC link could not be read", extra={"event": "smsc_unreachable", "provider": provider.name, "error": type(exc).__name__})
            events = []
        held = self._held.setdefault(provider.name, {})
        for event in events:
            # delivered again on a new connection, since it was never acknowledged: the newer copy is the one to answer
            for key in [k for k, earlier in held.items() if earlier == event and earlier.session != event.session]:
                del held[key]
            held[(event.session, event.sequence)] = event
        for key, event in list(held.items()):
            try:
                if isinstance(event, smpp.Receipt):
                    await self._receipt(provider.name, event)
                else:
                    await self._inbound(event)
            except asyncpg.DataError as exc:
                log.error("a delivery from the SMSC cannot be stored", extra={"event": "sms_unstorable", "error": type(exc).__name__})
            except Exception as exc:  # noqa: BLE001  whatever keeps it from being stored, it is kept and not acknowledged, in its order
                log.warning("a delivery from the SMSC is not stored yet", extra={"event": "sms_held", "error": type(exc).__name__})
                return
            del held[key]
            await outside.run("smsc", client.acknowledge, event)

    async def _receipt(self, provider: str, receipt: smpp.Receipt) -> None:
        async with self.db.unscoped() as conn:
            r = await conn.fetchrow(
                # a text of which only some parts were taken has their ids in `partial`, and nothing yet in provider or part_ids
                "select * from sms_message where (state = 'sent' and provider = $1 and exists "
                "(select 1 from unnest(part_ids) p where ltrim(lower(p), '0') = ltrim(lower($2), '0'))) "
                "or (state in ('queued', 'sending') and partial->>'provider' = $1 and exists "
                "(select 1 from jsonb_array_elements(partial->'parts') x where ltrim(lower(x->>1), '0') = ltrim(lower($2), '0'))) order by sent_at desc limit 1 for update",
                provider, receipt.message_id)
            if r is None:
                return
            if r["state"] != "sent":
                # one part was taken and another still waits: this part's receipt is kept, and the state stays the sender's unless the part failed
                if receipt.stat == "DELIVRD":
                    taken = [str(part[1]) for part in json.loads(r["partial"])["parts"]]
                    await conn.execute("update sms_message set delivered_ids = array(select distinct unnest(delivered_ids || $3::text[])) where tenant_id = $1 and key = $2",
                                       r["tenant_id"], r["key"], [p for p in taken if smpp.same_message_id(p, receipt.message_id)])
                elif receipt.stat in smpp.FINAL_STATS:
                    await conn.execute("update sms_message set state = 'undelivered', detail = $3 where tenant_id = $1 and key = $2",
                                       r["tenant_id"], r["key"], "%s err:%s" % (receipt.stat, receipt.err))
                return
            message = dispatch.Message("receipt", str(r["tenant_id"]), r["from_number"], r["to_number"], r["body"], state=r["state"],
                                       provider=provider, part_ids=tuple(r["part_ids"]), delivered_ids=set(r["delivered_ids"]), detail=r["detail"])
            self.dispatcher.adopt(message)
            self.dispatcher.on_receipt(provider, receipt)
            await conn.execute("update sms_message set state = $3, delivered_ids = $4, detail = $5 where tenant_id = $1 and key = $2",
                               r["tenant_id"], r["key"], message.state, sorted(message.delivered_ids), message.detail)

    async def _unlinked(self, conn, inbound: smpp.Inbound) -> None:
        """A text to a number no account holds now. One that has been texted from keeps its answers: a STOP sent back to it still binds whoever sent.
        Which campaign the number stood for is no longer known, so the stop is for every number of the account."""
        tenant_id = await conn.fetchval("select tenant_id from sms_message where from_number = $1 order by created_at desc limit 1", inbound.destination)
        if tenant_id is None:
            log.warning("a text came to a number no account holds", extra={"event": "sms_unowned_inbound"})
            return
        tenant = str(tenant_id)
        word, body = tendlc.said(inbound.text), inbound.text.replace("\x00", "")
        stopped_now = False
        if word in tendlc.STOP_WORDS:
            stopped_now = bool(await conn.fetchval("insert into sms_opt_out (tenant_id, from_number, recipient) values ($1::uuid, $2, $3) on conflict do nothing returning 1",
                                                   tenant, tendlc.EVERY_NUMBER, inbound.source))
        elif word in tendlc.START_WORDS:
            await conn.execute("delete from sms_opt_out where tenant_id = $1::uuid and recipient = $4 and from_number in ($2, $3)",
                               tenant, inbound.destination, tendlc.EVERY_NUMBER, inbound.source)
        if not stopped_now and await _said_lately(conn, tenant, inbound, body):
            return  # the carrier repeating the same text
        await conn.execute("insert into sms_inbound (tenant_id, from_number, to_number, body) values ($1::uuid, $2, $3, $4)",
                           tenant, inbound.source, inbound.destination, body)

    async def _inbound(self, inbound: smpp.Inbound) -> None:
        now = datetime.now(timezone.utc)
        async with self.db.unscoped() as conn:
            tenant_id = await conn.fetchval("select tenant_id from sms_number where e164 = $1", inbound.destination)
            if tenant_id is None:
                await self._unlinked(conn, inbound)
                return
            tenant = str(tenant_id)
            registry = await load_registry(conn, tenant, now)
            reply = registry.handle_inbound(tenant, inbound.destination, inbound.source, inbound.text)
            word, body = tendlc.said(inbound.text), inbound.text.replace("\x00", "")
            stopped_now = False
            if word in tendlc.STOP_WORDS:
                campaign = registry.numbers[inbound.destination][1]
                stopped_now = bool(await conn.fetchval(
                    "insert into sms_opt_out (tenant_id, from_number, recipient, campaigns) values ($1::uuid, $2, $3, array[$4::text]) "
                    "on conflict (tenant_id, from_number, recipient) do update set campaigns = sms_opt_out.campaigns || excluded.campaigns "
                    "where not sms_opt_out.campaigns @> excluded.campaigns returning 1",
                    tenant, inbound.destination, inbound.source, campaign))
                if not stopped_now:
                    # already opted out: one confirmation was enough, and the carrier delivering the same text again is not a second reply
                    reply = None
                    if await _said_lately(conn, tenant, inbound, body):
                        return
            elif word in tendlc.HELP_WORDS and await _said_lately(conn, tenant, inbound, body):
                return  # the same text again is the carrier repeating it: one answer was enough
            row = await conn.fetchval("insert into sms_inbound (tenant_id, from_number, to_number, body) values ($1::uuid, $2, $3, $4) returning id",
                                      tenant, inbound.source, inbound.destination, body)
            if word in tendlc.STOP_WORDS:
                pass
            elif word in tendlc.START_WORDS:
                # their own word also lifts what staff recorded for them
                await conn.execute(
                    "delete from sms_opt_out where tenant_id = $1::uuid and recipient = $4 and (from_number in ($2, $3) or $5 = any(campaigns) "
                    "or from_number in (select e164 from sms_number where tenant_id = $1::uuid and campaign_id = $5))",
                    tenant, inbound.destination, tendlc.EVERY_NUMBER, inbound.source, registry.numbers[inbound.destination][1])
            if reply:
                await conn.execute(
                    "insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values ($1::uuid, $2, $3, $4, $5, $6) on conflict do nothing",
                    tenant, "%s%d" % (AUTO, row), inbound.destination, inbound.source, reply, segments.count(reply))
