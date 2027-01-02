"""Texting from the hub: register who sends, record who agreed, queue a text, read what became of it.

A tenant registers its brand, campaign and number here. Whether the carriers verified the brand and approved the campaign is recorded by the operator
of the server, with the agency key, because a tenant saying "approved" about itself would open the gate. A change to what was ruled on (a brand's
type or tax id, a campaign's use or whether it is marketing) puts it back to pending.
"""
from __future__ import annotations

import hmac
import re
import uuid
from datetime import datetime, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.api.access import agency_key
from app.api.auth import Principal, requires
from app.smsgate import segments, service, tendlc

router = APIRouter(prefix="/api/sms")

E164 = r"^\+[1-9]\d{7,14}$"
NAME = r"^[A-Za-z0-9_.-]{1,64}$"
#: What people and contact lists put between the digits: spaces, brackets, dots, the dashes, and the unseen direction marks a phone adds to a copied number.
_BETWEEN = re.compile(r"[\s().\-\u2010-\u2015\u2212\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def tidy_number(value):
    """A number as it is written ("+1 (202) 555-0141") down to what is checked. "(0)" after a country code is the trunk zero, which is not dialled."""
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith("+"):
        value = value.replace("(0)", "")
    return _BETWEEN.sub("", value)


Phone = Annotated[str, Field(pattern=E164), BeforeValidator(tidy_number)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewBrand(Strict):
    brand_id: str = Field(pattern=NAME)
    type: tendlc.BrandType
    tax_id: str | None = Field(default=None, max_length=32)
    standard_daily_cap: int | None = Field(default=None, ge=1, le=10_000_000)


class NewCampaign(Strict):
    campaign_id: str = Field(pattern=NAME)
    brand_id: str = Field(pattern=NAME)
    use_case: str = Field(min_length=1, max_length=120)
    marketing: bool
    opt_out_reply: str = Field(min_length=1, max_length=320)
    help_reply: str = Field(min_length=1, max_length=320)


class NewNumber(Strict):
    campaign_id: str = Field(pattern=NAME)
    number: Phone


class OptIn(Strict):
    campaign_id: str = Field(pattern=NAME)
    recipient: Phone
    time_zone: str | None = Field(default=None, max_length=64)


class BrandWords(Strict):
    type: tendlc.BrandType
    tax_id: str | None = Field(default=None, max_length=32)


class BrandChange(BrandWords):
    #: What the screen showed when the change was typed; a save made from an older screen is refused.
    seen: BrandWords | None = None


class CampaignSeen(Strict):
    use_case: str
    marketing: bool
    opt_out_reply: str
    help_reply: str


class CampaignChange(Strict):
    use_case: str = Field(min_length=1, max_length=120)
    marketing: bool
    opt_out_reply: str = Field(min_length=1, max_length=320)
    help_reply: str = Field(min_length=1, max_length=320)
    #: As for a brand.
    seen: CampaignSeen | None = None


class Number(Strict):
    number: Phone


class Recipient(Strict):
    recipient: Phone


class Agreement(Strict):
    campaign_id: str = Field(pattern=NAME)
    recipient: Phone


class Ruling(Strict):
    status: tendlc.Status
    agency_key: str = Field(min_length=1, max_length=200)


class NewText(Strict):
    from_number: Phone
    to_number: Phone
    text: str = Field(min_length=1, max_length=1600)
    #: Send the same text under the same key again and nothing is queued twice.
    key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,80}$")


class Draft(Strict):
    text: str = Field(max_length=1600)


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: The most rows of who agreed or stopped that one answer lists; `find` reaches the rest.
CONSENTS = 100

#: One row for each agreement, with the stop that holds against its campaign's numbers, and one for each stop that has no agreement beside it.
_CONSENTS = (
    "select * from ("
    "select i.recipient, i.campaign_id, i.time_zone, i.recorded_at as agreed_at, s.recorded_at as stopped_at, s.source as stopped_by "
    "from sms_opt_in i left join lateral (select o.recorded_at, o.source from sms_opt_out o where o.recipient = i.recipient and "
    "(o.from_number = '*' or i.campaign_id = any(o.campaigns) or o.from_number in (select e164 from sms_number n where n.campaign_id = i.campaign_id)) "
    "order by (o.source = 'reply') desc, o.recorded_at limit 1) s on true "
    "union all "
    "select o.recipient, null, null, null, min(o.recorded_at), max(o.source) filter (where o.source = 'staff') from sms_opt_out o "
    "where not exists (select 1 from sms_opt_in i where i.recipient = o.recipient) group by o.recipient"
    ") c where $1 = '' or position($1 in c.recipient) > 0 "
    "order by coalesce(c.stopped_at, c.agreed_at) desc, c.recipient, c.campaign_id limit $2")


def _consent(row) -> dict:
    stamp = lambda at: None if at is None else at.isoformat()
    # a stop with no agreement is a reply unless staff recorded it
    stopped_by = None if row["stopped_at"] is None else (row["stopped_by"] or "reply")
    return {"recipient": row["recipient"], "campaign_id": row["campaign_id"], "time_zone": row["time_zone"], "agreed_at": stamp(row["agreed_at"]),
            "stopped_at": stamp(row["stopped_at"]), "stopped_by": stopped_by}


#: How many texts and replies one answer lists until more are asked for.
TEXTS, REPLIES = 50, 20


@router.get("")
async def overview(request: Request, find: str = Query(default="", max_length=60), texts: int = Query(default=TEXTS, ge=1, le=5000),
                   replies: int = Query(default=REPLIES, ge=1, le=5000), principal: Principal = Depends(requires("read:sms"))):
    """The registration, who agreed and who stopped, the newest texts both ways, and whether this server has a link to send them on. `find` keeps
    the agreements, texts and replies of the numbers holding those digits."""
    digits = "".join(ch for ch in tidy_number(find) if ch in "+0123456789")
    if find.strip() and not digits:
        digits = "none"  # words are no part of a number, so they find nothing rather than everything
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        brands = await conn.fetch("select brand_id, type, status, tax_id from sms_brand order by brand_id")
        campaigns = await conn.fetch("select campaign_id, brand_id, use_case, marketing, status, opt_out_reply, help_reply from sms_campaign order by campaign_id")
        numbers = await conn.fetch("select e164, campaign_id from sms_number order by e164")
        opt_ins = await conn.fetchval("select count(*) from sms_opt_in")
        stopped = await conn.fetchval("select count(distinct recipient) from sms_opt_out")
        consents = await conn.fetch(_CONSENTS, digits, CONSENTS)
        messages = await conn.fetch("select key, from_number, to_number, body, segments, state, detail, created_at, "
                                    "case when state = 'dead' then coalesce(jsonb_array_length(partial->'parts'), 0) else 0 end as parts_sent from sms_message "
                                    "where $1 = '' or position($1 in to_number) > 0 order by created_at desc, key limit $2", digits, texts + 1)
        # `answered` is a reply a person need not be asked about: the number is stopped, or it has since texted a word that starts again
        inbound = await conn.fetch(
            "select i.from_number, i.to_number, i.body, i.received_at, "
            "exists(select 1 from sms_opt_out o where o.recipient = i.from_number) or exists(select 1 from sms_inbound s "
            "where s.from_number = i.from_number and s.id > i.id and btrim(upper(s.body), ' .!,') = any($3::text[])) as answered "
            "from sms_inbound i where $1 = '' or position($1 in i.from_number) > 0 order by i.id desc limit $2", digits, replies + 1, sorted(tendlc.START_WORDS))
    return {
        "can_send": request.app.state.sms is not None,
        "brands": [dict(r) for r in brands],
        "campaigns": [dict(r) for r in campaigns],
        "numbers": [{"number": r["e164"], "campaign_id": r["campaign_id"]} for r in numbers],
        "opt_ins": opt_ins,
        "opt_outs": stopped,
        "consents": [_consent(r) for r in consents],
        "messages": [{**dict(r), "created_at": r["created_at"].isoformat()} for r in messages[:texts]],
        "inbound": [{"from_number": r["from_number"], "to_number": r["to_number"], "body": r["body"], "received_at": r["received_at"].isoformat(),
                     "asks_to_stop": not r["answered"] and tendlc.may_ask_to_stop(r["body"])} for r in inbound[:replies]],
        "older_texts": len(messages) > texts,
        "older_replies": len(inbound) > replies,
    }


@router.post("/segments")
async def count_segments(body: Draft, principal: Principal = Depends(requires("read:sms"))):
    """How many billable segments a draft is, before anything is sent."""
    if not body.text:
        return {"segments": 0, "encoding": "gsm7"}
    cut = segments.split(body.text)
    return {"segments": cut.count, "encoding": cut.encoding}


def _sentence(exc: Exception) -> str:
    """A registry rule's words as a sentence."""
    words = str(exc)
    return words[:1].upper() + words[1:] + "."


async def _register(request: Request, tenant_id: str, add, sql: str, *args):
    """One registration rule checked by the registry itself, then the row."""
    async with request.app.state.db.tenant(tenant_id) as conn:
        registry = await service.load_registry(conn, tenant_id, _now())
        try:
            add(registry)
        except tendlc.ComplianceError as exc:
            raise HTTPException(422, _sentence(exc)) from None
        try:
            await conn.execute(sql, *args)
        except asyncpg.UniqueViolationError:
            raise HTTPException(409, "That is already registered.") from None


@router.post("/brands", status_code=status.HTTP_201_CREATED)
async def add_brand(body: NewBrand, request: Request, principal: Principal = Depends(requires("write:connections"))):
    tenant = principal.tenant_id
    brand = tendlc.Brand(tenant, body.brand_id, body.type, body.tax_id, standard_daily_cap=body.standard_daily_cap)
    await _register(request, tenant, lambda r: r.add_brand(brand),
                    "insert into sms_brand (tenant_id, brand_id, type, tax_id, standard_daily_cap) values ($1::uuid, $2, $3, $4, $5)",
                    tenant, body.brand_id, body.type.value, body.tax_id, body.standard_daily_cap)
    return {"brand_id": body.brand_id, "status": "pending"}


@router.post("/campaigns", status_code=status.HTTP_201_CREATED)
async def add_campaign(body: NewCampaign, request: Request, principal: Principal = Depends(requires("write:connections"))):
    tenant = principal.tenant_id
    campaign = tendlc.Campaign(tenant, body.campaign_id, body.brand_id, body.use_case, body.marketing, body.opt_out_reply, body.help_reply)
    await _register(request, tenant, lambda r: r.add_campaign(campaign),
                    "insert into sms_campaign (tenant_id, campaign_id, brand_id, use_case, marketing, opt_out_reply, help_reply) "
                    "values ($1::uuid, $2, $3, $4, $5, $6, $7)",
                    tenant, body.campaign_id, body.brand_id, body.use_case, body.marketing, body.opt_out_reply, body.help_reply)
    return {"campaign_id": body.campaign_id, "status": "pending"}


@router.post("/numbers", status_code=status.HTTP_201_CREATED)
async def link_number(body: NewNumber, request: Request, principal: Principal = Depends(requires("write:connections"))):
    tenant = principal.tenant_id
    await _register(request, tenant, lambda r: r.link_number(tenant, body.campaign_id, body.number),
                    "insert into sms_number (e164, tenant_id, campaign_id) values ($1, $2::uuid, $3)", body.number, tenant, body.campaign_id)
    return {"number": body.number}


@router.post("/opt-ins", status_code=status.HTTP_201_CREATED)
async def record_opt_in(body: OptIn, request: Request, principal: Principal = Depends(requires("write:sync"))):
    if body.time_zone:
        try:
            ZoneInfo(body.time_zone)
        except (KeyError, ValueError):
            raise HTTPException(422, "Give a time zone like America/Chicago.") from None
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        try:
            # the day they agreed stays the day first recorded; recording again adds or corrects the time zone
            await conn.execute(
                "insert into sms_opt_in (tenant_id, campaign_id, recipient, time_zone) values ($1::uuid, $2, $3, $4) "
                "on conflict (tenant_id, campaign_id, recipient) do update set time_zone = coalesce(excluded.time_zone, sms_opt_in.time_zone)",
                principal.tenant_id, body.campaign_id, body.recipient, body.time_zone)
        except asyncpg.ForeignKeyViolationError:
            raise HTTPException(404, "There is no such campaign.") from None
        stopped = await conn.fetchval(
            "select exists (select 1 from sms_opt_out o where o.recipient = $2 and (o.from_number = '*' or $1 = any(o.campaigns) or o.from_number in "
            "(select e164 from sms_number where campaign_id = $1)))", body.campaign_id, body.recipient)
    return {"recipient": body.recipient, "stopped": stopped}


@router.post("/opt-ins/remove")
async def remove_opt_in(body: Agreement, request: Request, principal: Principal = Depends(requires("write:sync"))):
    """Take an agreement off the record. A text already waiting for this person on this campaign is then not sent."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("delete from sms_opt_in where campaign_id = $1 and recipient = $2 returning 1", body.campaign_id, body.recipient) is None:
            raise HTTPException(404, "No agreement is recorded for that number on that campaign.")
    return {"recipient": body.recipient}


@router.post("/recipients/erase")
async def erase_recipient(body: Recipient, request: Request, principal: Principal = Depends(requires("write:connections"))):
    """A person asked to be erased: what was texted to them and what they replied is wiped and their agreements are removed. A stop stays."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        found = await service.erase(conn, body.recipient)
    if not any(found.values()):
        raise HTTPException(404, "Nothing is kept about that number.")
    return {"recipient": body.recipient, **found}


@router.post("/opt-outs", status_code=status.HTTP_201_CREATED)
async def record_stop(body: Recipient, request: Request, principal: Principal = Depends(requires("write:sync"))):
    """A person asked by phone or mail to be texted no more: none of the account's numbers texts them after this."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        await conn.execute("insert into sms_opt_out (tenant_id, from_number, recipient, source) values ($1::uuid, $2, $3, 'staff') on conflict do nothing",
                           principal.tenant_id, tendlc.EVERY_NUMBER, body.recipient)
    return {"recipient": body.recipient}


@router.post("/opt-outs/remove")
async def remove_stop(body: Recipient, request: Request, principal: Principal = Depends(requires("write:sync"))):
    """Take back a stop that staff recorded, for one entered by mistake. A STOP the person sent stays until they send START."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("delete from sms_opt_out where recipient = $1 and source = 'staff' returning 1", body.recipient) is None:
            raise HTTPException(409, "Only a stop your team recorded can be taken back here. A STOP they sent is lifted when they send START.")
    return {"recipient": body.recipient}


@router.post("/brands/{brand_id}")
async def change_brand(brand_id: str, body: BrandChange, request: Request, principal: Principal = Depends(requires("write:connections"))):
    tenant = principal.tenant_id
    async with request.app.state.db.tenant(tenant) as conn:
        registry = await service.load_registry(conn, tenant, _now())
        earlier = registry.brands.get((tenant, brand_id))
        if earlier is None:
            raise HTTPException(404, "That brand is not registered.")
        if body.seen and (body.seen.type, body.seen.tax_id or None) != (earlier.type, earlier.tax_id or None):
            raise HTTPException(409, "Brand %s was changed since you saw it. Check it and save again." % brand_id)
        same = (earlier.type, earlier.tax_id or None) == (body.type, body.tax_id or None)
        kept = earlier.status if same else tendlc.Status.PENDING
        try:
            registry.change_brand(tendlc.Brand(tenant, brand_id, body.type, body.tax_id, kept, earlier.standard_daily_cap))
        except tendlc.ComplianceError as exc:
            raise HTTPException(422, _sentence(exc)) from None
        await conn.execute("update sms_brand set type = $2, tax_id = $3, status = $4 where brand_id = $1", brand_id, body.type.value, body.tax_id, kept.value)
    return {"brand_id": brand_id, "status": kept.value}


@router.post("/campaigns/{campaign_id}")
async def change_campaign(campaign_id: str, body: CampaignChange, request: Request, principal: Principal = Depends(requires("write:connections"))):
    tenant = principal.tenant_id
    async with request.app.state.db.tenant(tenant) as conn:
        registry = await service.load_registry(conn, tenant, _now())
        earlier = registry.campaigns.get((tenant, campaign_id))
        if earlier is None:
            raise HTTPException(404, "That campaign is not registered.")
        held = CampaignSeen(use_case=earlier.use_case, marketing=earlier.marketing, opt_out_reply=earlier.opt_out_reply or "", help_reply=earlier.help_reply or "")
        if body.seen and body.seen != held:
            raise HTTPException(409, "Campaign %s was changed since you saw it. Check it and save again." % campaign_id)
        same = (earlier.use_case, earlier.marketing) == (body.use_case, body.marketing)
        kept = earlier.status if same else tendlc.Status.PENDING
        try:
            registry.change_campaign(tendlc.Campaign(tenant, campaign_id, earlier.brand_id, body.use_case, body.marketing, body.opt_out_reply, body.help_reply, kept))
        except tendlc.ComplianceError as exc:
            raise HTTPException(422, _sentence(exc)) from None
        await conn.execute("update sms_campaign set use_case = $2, marketing = $3, opt_out_reply = $4, help_reply = $5, status = $6 where campaign_id = $1",
                           campaign_id, body.use_case, body.marketing, body.opt_out_reply, body.help_reply, kept.value)
    return {"campaign_id": campaign_id, "status": kept.value}


@router.post("/brands/{brand_id}/remove")
async def remove_brand(brand_id: str, request: Request, principal: Principal = Depends(requires("write:connections"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("select 1 from sms_campaign where brand_id = $1 limit 1", brand_id):
            raise HTTPException(409, "Remove this brand's campaigns first.")
        if await conn.fetchval("delete from sms_brand where brand_id = $1 returning 1", brand_id) is None:
            raise HTTPException(404, "That brand is not registered.")
    return {"removed": brand_id}


@router.post("/campaigns/{campaign_id}/remove")
async def remove_campaign(campaign_id: str, request: Request, principal: Principal = Depends(requires("write:connections"))):
    """The agreements recorded for the campaign go with it. Stops stay: they are held against numbers, not campaigns."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("select 1 from sms_number where campaign_id = $1 limit 1", campaign_id):
            raise HTTPException(409, "Unlink this campaign's numbers first.")
        if await conn.fetchval("delete from sms_campaign where campaign_id = $1 returning 1", campaign_id) is None:
            raise HTTPException(404, "That campaign is not registered.")
    return {"removed": campaign_id}


@router.post("/numbers/remove")
async def unlink_number(body: Number, request: Request, principal: Principal = Depends(requires("write:connections"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval("delete from sms_number where e164 = $1 returning 1", body.number) is None:
            raise HTTPException(404, "That number is not linked.")
    return {"removed": body.number}


async def _rule(request: Request, principal: Principal, body: Ruling, sql: str, name: str):
    expected = agency_key()
    if expected is None:
        raise HTTPException(403, "This server has no agency key, so no approval can be recorded here: whoever runs it sets AGENCY_KEY.")
    if not hmac.compare_digest(body.agency_key.encode(), expected.encode()):
        raise HTTPException(403, "That agency key is not this server's.")
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval(sql, name, body.status.value) is None:
            raise HTTPException(404, "That is not registered.")
    return {"status": body.status.value}


@router.post("/brands/{brand_id}/status")
async def rule_brand(brand_id: str, body: Ruling, request: Request, principal: Principal = Depends(requires("write:connections"))):
    if body.status is tendlc.Status.APPROVED:
        raise HTTPException(422, "A brand is verified; a campaign is approved.")
    return await _rule(request, principal, body, "update sms_brand set status = $2 where brand_id = $1 returning 1", brand_id)


@router.post("/campaigns/{campaign_id}/status")
async def rule_campaign(campaign_id: str, body: Ruling, request: Request, principal: Principal = Depends(requires("write:connections"))):
    if body.status is tendlc.Status.VERIFIED:
        raise HTTPException(422, "A campaign is approved; a brand is verified.")
    return await _rule(request, principal, body, "update sms_campaign set status = $2 where campaign_id = $1 returning 1", campaign_id)


@router.post("/messages", status_code=status.HTTP_202_ACCEPTED)
async def send(body: NewText, request: Request, background: BackgroundTasks, principal: Principal = Depends(requires("write:sync"))):
    """Ask the gate, and put the text in the outbox. The clock sends it."""
    if request.app.state.sms is None:
        raise HTTPException(409, "This server has no SMS provider set up, so nothing was queued.")
    # the clock would send it within a minute; a person waiting on the screen should not have to
    background.add_task(request.app.state.sms.run)
    key = body.key or uuid.uuid4().hex
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        try:
            return await service.queue(conn, principal.tenant_id, key, body.from_number, body.to_number, body.text, _now())
        except service.Refused as exc:
            raise HTTPException(422, service.REASONS.get(exc.reason, exc.reason)) from None
        except service.KeyTaken:
            raise HTTPException(409, "That send key was used for a different text, so nothing was queued.") from None
