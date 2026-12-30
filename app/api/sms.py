"""Texting from the hub: register who sends, record who agreed, queue a text, read what became of it.

A tenant registers its brand, campaign and number here. Whether the carriers verified the brand and approved the campaign is recorded by the operator
of the server, with the agency key, because a tenant saying "approved" about itself would open the gate.
"""
from __future__ import annotations

import hmac
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.access import agency_key
from app.api.auth import Principal, requires
from app.smsgate import segments, service, tendlc

router = APIRouter(prefix="/api/sms")

E164 = r"^\+[1-9]\d{7,14}$"
NAME = r"^[A-Za-z0-9_.-]{1,64}$"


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
    number: str = Field(pattern=E164)


class OptIn(Strict):
    campaign_id: str = Field(pattern=NAME)
    recipient: str = Field(pattern=E164)
    time_zone: str | None = Field(default=None, max_length=64)


class Ruling(Strict):
    status: tendlc.Status
    agency_key: str = Field(min_length=1, max_length=200)


class NewText(Strict):
    from_number: str = Field(pattern=E164)
    to_number: str = Field(pattern=E164)
    text: str = Field(min_length=1, max_length=1600)
    #: Send the same text under the same key again and nothing is queued twice.
    key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,80}$")


class Draft(Strict):
    text: str = Field(max_length=1600)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@router.get("")
async def overview(request: Request, principal: Principal = Depends(requires("read:sms"))):
    """The registration, the newest texts both ways, and whether this server has a link to send them on."""
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        brands = await conn.fetch("select brand_id, type, status from sms_brand order by brand_id")
        campaigns = await conn.fetch("select campaign_id, brand_id, use_case, marketing, status from sms_campaign order by campaign_id")
        numbers = await conn.fetch("select e164, campaign_id from sms_number order by e164")
        opt_ins = await conn.fetchval("select count(*) from sms_opt_in")
        stopped = await conn.fetchval("select count(*) from sms_opt_out")
        messages = await conn.fetch("select key, from_number, to_number, body, segments, state, detail, created_at from sms_message order by created_at desc limit 50")
        inbound = await conn.fetch("select from_number, to_number, body, received_at from sms_inbound order by id desc limit 20")
    return {
        "can_send": request.app.state.sms is not None,
        "brands": [dict(r) for r in brands],
        "campaigns": [dict(r) for r in campaigns],
        "numbers": [{"number": r["e164"], "campaign_id": r["campaign_id"]} for r in numbers],
        "opt_ins": opt_ins,
        "opt_outs": stopped,
        "messages": [{**dict(r), "created_at": r["created_at"].isoformat()} for r in messages],
        "inbound": [{**dict(r), "received_at": r["received_at"].isoformat()} for r in inbound],
    }


@router.post("/segments")
async def count_segments(body: Draft, principal: Principal = Depends(requires("read:sms"))):
    """How many billable segments a draft is, before anything is sent."""
    if not body.text:
        return {"segments": 0, "encoding": "gsm7"}
    cut = segments.split(body.text)
    return {"segments": cut.count, "encoding": cut.encoding}


async def _register(request: Request, tenant_id: str, add, sql: str, *args):
    """One registration rule checked by the registry itself, then the row."""
    async with request.app.state.db.tenant(tenant_id) as conn:
        registry = await service.load_registry(conn, tenant_id, _now())
        try:
            add(registry)
        except tendlc.ComplianceError as exc:
            raise HTTPException(422, str(exc)) from None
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
            await conn.execute(
                "insert into sms_opt_in (tenant_id, campaign_id, recipient, time_zone) values ($1::uuid, $2, $3, $4) "
                "on conflict (tenant_id, campaign_id, recipient) do update set time_zone = excluded.time_zone, recorded_at = now()",
                principal.tenant_id, body.campaign_id, body.recipient, body.time_zone)
        except asyncpg.ForeignKeyViolationError:
            raise HTTPException(404, "no such campaign") from None
    return {"recipient": body.recipient}


async def _rule(request: Request, principal: Principal, body: Ruling, sql: str, name: str):
    expected = agency_key()
    if expected is None or not hmac.compare_digest(body.agency_key.encode(), expected.encode()):
        raise HTTPException(403, "That agency key is not this server's.")
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        if await conn.fetchval(sql, name, body.status.value) is None:
            raise HTTPException(404, "not registered")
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
