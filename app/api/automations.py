"""The routes of the flows in app/automations/: connected tools, shipments, receipts, ads, page comments, disputes, and the four vendor webhooks.

A route that writes to a customer facing account or an ad account does nothing until the request says `confirm: true`; without it the answer says what would be
written. A webhook takes no credential: the vendor's signature over the raw body is the authentication, and the token in its address only says which tenant it is for.

CONFIGURATION: CREDENTIAL_KEYS (as for platforms). PUBLIC_URL, this server's https address, lets the hub register ClickUp's webhook itself.
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import logging
import uuid
from typing import Any, Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app import holds
from app import access_rules
from app.api.auth import Principal, requires
from app.api.esign import attachment_header
from app.api.refused import Refused, named
from app.automations import ads, comments, disputes, receipts, shipping, tools
from app.automations.words import passing, why
from app.connectors.base import ConnectorError
from app.crypto import CryptoError
from app.orchestration import carriers
from app.orchestration.clickup import ClickUpWebhookReceiver
from app.orchestration.dropbox import DropboxWebhookReceiver
from app.orchestration.errors import AuthError, OrchestrationError, OutcomeUnknown
from app.orchestration.meta_ads_write import GuardRefused
from app.orchestration.meta_page_comments import MetaWebhookReceiver
from app.orchestration.track17 import Track17Webhook

log = logging.getLogger("hub")
router = APIRouter()

MAX_HOOK_BODY = 1024 * 1024


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _failed(vendor: str, exc: BaseException) -> str:
    """What a vendor's failure came to, as whole sentences: who, what, and whether to try again."""
    words = why(vendor, exc)
    if not words.endswith((".", "?", "!")):
        words += "."
    return words + " Try again in a few minutes." if passing(exc) else words


@contextlib.contextmanager
def answered(vendor: str = "A connected tool"):
    """The failures of a flow, as the answers a person can act on. Nothing here is a 5xx: this server answered.

    `vendor` names who was being asked, for a failure that does not carry its own name (app/automations/words.py `Named`)."""
    try:
        yield
    except tools.NotConnected as exc:
        raise HTTPException(409, str(exc)) from None
    except holds.StillHeld:
        raise HTTPException(409, "The same change is still being made. Look again in a minute.") from None
    except (ads.Stale, comments.Stale, disputes.Stale) as exc:
        raise HTTPException(409, str(exc)) from None
    except (ads.Refused, comments.Refused, disputes.Refused, receipts.Refused, shipping.Refused, tools.BadFields, GuardRefused) as exc:
        raise HTTPException(422, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except CryptoError:
        raise HTTPException(409, "This server has no usable credential key, so it cannot keep or open a token.") from None
    except AuthError as exc:
        raise HTTPException(422, why(getattr(exc, "vendor", vendor), exc)[:400]) from None
    except OutcomeUnknown as exc:
        log.warning("a change got no answer", extra={"event": "vendor_no_answer"})
        raise HTTPException(424, "%s did not answer, so the change may or may not have been made. Look there before you try again." % getattr(exc, "vendor", vendor)) from None
    except (OrchestrationError, ConnectorError) as exc:
        log.warning("a vendor answered with a failure", extra={"event": "vendor_failed"})
        raise HTTPException(424, _failed(getattr(exc, "vendor", vendor), exc)[:400]) from None
    except httpx.HTTPError:
        log.exception("a vendor could not be reached", extra={"event": "vendor_unreachable"})
        raise HTTPException(424, "%s could not be reached. Try again in a few minutes." % vendor) from None


def _uuid(value: str, what: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(404, "no such %s" % what) from None


def _dbs(request: Request):
    return request.app.state.db, request.app.state.worker_db


# ---------------------------------------------------------------------------------------------- connected tools
class ToolFields(Body):
    fields: dict[str, str] = Field(max_length=12)


@router.get("/api/tools")
async def list_tools(request: Request, principal: Principal = Depends(requires("write:connections"))):
    return {"tools": await tools.listed(*_dbs(request), principal.tenant_id)}


@router.post("/api/tools/{name}", status_code=201)
async def connect_tool(name: str, body: ToolFields, request: Request, principal: Principal = Depends(requires("write:connections"))):
    if name not in tools.TOOLS:
        raise HTTPException(404, "no such tool")
    label = tools.TOOLS[name].label
    with answered():
        try:
            connected = await tools.connect(request.app.state.db, request.app.state.worker_db, principal.tenant_id, name, body.fields)
            if name in ("track17", "clickup", "klaviyo"):
                # an order that gave up while this tool was broken is tried again, or it would sit there until someone saved it unchanged; one still being
                # tried has its wait shortened to a minute
                async with request.app.state.db.tenant(principal.tenant_id) as conn:
                    await conn.execute("update shipment set status = 'pending', attempts = 0, updated_at = now() where status in ('failed', 'pending') and removed_at is null")
            return connected
        except tools.Unanswered as exc:
            raise HTTPException(424, str(exc)) from None
        except UnicodeEncodeError:  # before ValueError, which it is a kind of: the words of a codec say nothing to a person
            typed = [key for key, value in body.fields.items() if not str(value).isascii()]
            raise Refused("A key holds a character that cannot be part of one, such as a curly quote. Paste it again.", typed) from None
        except ValueError as exc:  # a client refused its own arguments
            raise Refused(str(exc), getattr(exc, "fields", None) or named(str(exc), tools.TOOLS[name].fields)) from None
        except AuthError:
            typed = [f.key for f in tools.TOOLS[name].fields if f.secret and str(body.fields.get(f.key, "")).strip()]
            raise Refused("%s did not accept that. Check what you typed and try again.%s" % (label, tools.TOOLS[name].refusal), typed) from None
        except (OrchestrationError, ConnectorError) as exc:
            code = getattr(exc, "status", None)
            # busy or broken says nothing about what was typed, so it must not read as a wrong key
            if getattr(exc, "retryable", False) or code is None or code == 429 or code >= 500:
                raise HTTPException(424, "%s is busy or down, so nothing was saved. Try again in a moment." % label) from None
            raise HTTPException(424, "%s refused the request (error %d), so nothing was saved. Check what you typed." % (label, code)) from None
        except httpx.HTTPError:
            raise HTTPException(424, "%s could not be reached, so nothing was saved. Try again in a moment." % label) from None


@router.post("/api/tools/{name}/disconnect")
async def disconnect_tool(name: str, request: Request, principal: Principal = Depends(requires("write:connections"))):
    if name not in tools.TOOLS or not await tools.disconnect(request.app.state.db, principal.tenant_id, name):
        raise HTTPException(404, "that tool is not connected")
    return {"disconnected": name}


# ---------------------------------------------------------------------------------------------- shipments
class NewShipment(Body):
    order_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9#._-]+$")
    tracking_number: str = Field(min_length=5, max_length=64, pattern=r"^[A-Za-z0-9 -]+$")
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    carrier: int | None = Field(default=None, ge=1, le=2_147_483_647)  # the column is a 32 bit integer
    value: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    items: list[str] = Field(default_factory=list, max_length=50)
    was: str | None = Field(default=None, max_length=64)  # the number the screen showed, when a followed order is edited


@router.get("/api/shipments")
async def list_shipments(request: Request, find: str = Query(default="", max_length=64), principal: Principal = Depends(requires("read:work"))):
    db = request.app.state.db
    return {"shipments": await shipping.listed(db, principal.tenant_id, find.strip()), "older": await shipping.older(db, principal.tenant_id)}


@router.post("/api/shipments")
async def add_shipment(body: NewShipment, request: Request, principal: Principal = Depends(requires("write:work"))):
    """Follow an order. Sent again unchanged, an order that finished is left alone and one that did not is run again."""
    app_db, worker_db = _dbs(request)
    order = {**body.model_dump(), "tracking_number": body.tracking_number.replace(" ", ""), "shipped_at": None}
    with answered():
        try:
            order_id, changed = await shipping.save(app_db, principal.tenant_id, order)
        except shipping.Stale as exc:
            raise HTTPException(409, str(exc)) from None
    if not changed:
        return {"order_id": order_id, "status": "unchanged"}
    try:
        return await shipping.run(app_db, worker_db, principal.tenant_id, order_id)
    except shipping.Busy:
        # what was typed is already kept, so this is not a refusal: the run that holds the order sends it
        return {"order_id": order_id, "status": "pending", "note": shipping.WAITS}


@router.get("/api/shipments/carriers")
async def find_carriers(find: str = Query(min_length=2, max_length=64), principal: Principal = Depends(requires("read:work"))):
    """The carrier codes whose carrier's name holds what was typed (app/orchestration/carriers.py)."""
    try:
        matches, total = await carriers.search(find)
    except carriers.Unreadable:
        raise HTTPException(503, "17TRACK's carrier list could not be read. Try again, or look the code up on 17track.net.") from None
    return {"carriers": matches, "total": total}


class FollowedOrder(Body):
    order_id: str = Field(min_length=1, max_length=64)


@router.post("/api/shipments/remove")
async def remove_shipment(body: FollowedOrder, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        await shipping.remove(request.app.state.db, principal.tenant_id, body.order_id)
    return {"removed": body.order_id}


async def _hook_body(request: Request) -> bytes:
    raw = await request.body()
    if len(raw) > MAX_HOOK_BODY:
        raise HTTPException(413, "too large")
    return raw


async def _hooked(request: Request, tool: str, token: str) -> tools.Connected:
    found = await tools.by_hook(request.app.state.worker_db, tool, token)
    if found is None:
        raise HTTPException(404, "no such address")
    return found


@router.post("/api/webhooks/17track/{token}")
async def track17_hook(token: str, request: Request):
    found = await _hooked(request, "track17", token)
    events: list[dict[str, Any]] = []
    reply = Track17Webhook(found.values["key"], events.append, hook_id=token).handle(token, dict(request.headers), await _hook_body(request))
    if reply.status != 200:
        raise HTTPException(reply.status, "not accepted")
    app_db, worker_db = _dbs(request)
    try:
        outcomes = [await shipping.on_tracking(app_db, worker_db, found.tenant_id, event) for event in events]
    except Exception:  # noqa: BLE001  a 500 is how 17TRACK is asked to push again
        log.warning("tracking push not handled", extra={"event": "tracking_push_failed"})
        raise HTTPException(500, "not handled yet") from None
    return {"outcomes": outcomes}


@router.post("/api/webhooks/clickup/{token}")
async def clickup_hook(token: str, request: Request):
    found = await _hooked(request, "clickup", token)
    if not found.values.get("webhook_secret"):
        raise HTTPException(401, "no webhook secret is held")
    events: list[dict[str, Any]] = []
    reply = ClickUpWebhookReceiver(token, found.values["webhook_secret"], events.append).handle(token, dict(request.headers), await _hook_body(request))
    if reply.status != 200:
        raise HTTPException(reply.status, "not accepted")
    matched = [await shipping.on_task_event(request.app.state.db, found.tenant_id, event) for event in events]
    return {"matched": sum(matched)}


# ---------------------------------------------------------------------------------------------- receipts
class NewReceipt(Body):
    name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=4, max_length=receipts.MAX_BYTES * 4 // 3 + 8)


@router.get("/api/receipts")
async def list_receipts(request: Request, find: str = Query(default="", max_length=120), principal: Principal = Depends(requires("read:work"))):
    db = request.app.state.db
    return {"receipts": await receipts.listed(db, principal.tenant_id, find.strip()), "skipped": await receipts.skipped(db, principal.tenant_id),
            "older": await receipts.older(db, principal.tenant_id)}


@router.get("/api/receipts/export")
async def export_receipts(request: Request, principal: Principal = Depends(requires("read:work"))):
    access_rules.require(principal, access_rules.DOWNLOAD_FILE)
    return {"receipts": await receipts.everything(request.app.state.db, principal.tenant_id)}


class ReceiptEdit(Body):
    figures: dict[str, str] = Field(default_factory=dict, max_length=4)
    vendor: str | None = Field(default=None, max_length=200)
    receipt_date: str | None = Field(default=None, max_length=40)
    currency: str | None = Field(default=None, max_length=10)
    seen: dict[str, str] | None = Field(default=None, max_length=8)  # what the screen showed, so a correction made elsewhere is not overwritten


@router.get("/api/receipts/{receipt_id}/file")
async def receipt_file(receipt_id: str, request: Request, principal: Principal = Depends(requires("read:work"))):
    access_rules.require(principal, access_rules.DOWNLOAD_FILE)
    try:
        name, data = await receipts.file(request.app.state.db, principal.tenant_id, _uuid(receipt_id, "receipt"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    return Response(content=data, media_type="application/octet-stream", headers={"Content-Disposition": attachment_header(name)})


@router.post("/api/receipts/{receipt_id}/edit")
async def edit_receipt(receipt_id: str, body: ReceiptEdit, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        try:
            return await receipts.edit(request.app.state.db, principal.tenant_id, _uuid(receipt_id, "receipt"), body.figures, body.vendor, body.receipt_date, body.currency, body.seen)
        except receipts.Stale as exc:
            raise HTTPException(409, str(exc)) from None


@router.post("/api/receipts/{receipt_id}/remove")
async def remove_receipt(receipt_id: str, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        await receipts.remove(request.app.state.db, principal.tenant_id, _uuid(receipt_id, "receipt"))
    return {"removed": receipt_id}


@router.post("/api/receipts/skipped/{skipped_id}/dismiss")
async def dismiss_skipped(skipped_id: str, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        await receipts.dismiss(request.app.state.db, principal.tenant_id, _uuid(skipped_id, "file"))
    return {"dismissed": skipped_id}


@router.post("/api/receipts")
async def add_receipt(body: NewReceipt, request: Request, principal: Principal = Depends(requires("write:work"))):
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "the file did not arrive whole") from None
    if not data or len(data) > receipts.MAX_BYTES or not body.name.lower().endswith(receipts.READABLE):
        raise HTTPException(422, "Give a PNG, JPEG, TIFF or PDF of at most 5 MB.")
    app_db, worker_db = _dbs(request)
    with answered("Amazon Textract"):
        try:
            return await receipts.read(app_db, worker_db, principal.tenant_id, body.name, data, "upload")
        except receipts.Busy as exc:
            raise HTTPException(409, str(exc)) from None


@router.post("/api/receipts/inbox")
async def read_inbox(request: Request, principal: Principal = Depends(requires("write:work"))):
    """Read the watched Dropbox folder now, without waiting for its notice or the clock."""
    app_db, worker_db = _dbs(request)
    with answered("Dropbox"):
        for tool in ("dropbox", "textract"):
            await tools.need(worker_db, principal.tenant_id, tool)
        try:
            return await receipts.process_inbox(app_db, worker_db, principal.tenant_id)
        except OrchestrationError as exc:
            # the reading wrote on the connection what a person can do about it, which says more than the vendor's code
            said = next((t["connected"]["problem"] for t in await tools.listed(app_db, worker_db, principal.tenant_id) if t["tool"] == "dropbox" and t["connected"]), None)
            if not said:
                raise
            raise HTTPException(422 if isinstance(exc, AuthError) else 424, said) from None


class SeenFigures(Body):
    seen: dict[str, str] | None = Field(default=None, max_length=4)  # the figures the screen showed


@router.post("/api/receipts/{receipt_id}/confirm")
async def confirm_receipt(receipt_id: str, request: Request, body: SeenFigures | None = None, principal: Principal = Depends(requires("write:work"))):
    with answered():
        try:
            found = await receipts.confirm(request.app.state.db, principal.tenant_id, _uuid(receipt_id, "receipt"), body.seen if body else None)
        except receipts.Stale as exc:
            raise HTTPException(409, str(exc)) from None
        if not found:
            raise HTTPException(404, receipts.REMOVED)
    return {"confirmed": receipt_id}


@router.get("/api/webhooks/dropbox/{token}")
async def dropbox_challenge(token: str, request: Request):
    found = await _hooked(request, "dropbox", token)
    reply = DropboxWebhookReceiver(found.values["app_secret"], lambda account: None).challenge(dict(request.query_params))
    return Response(reply.body, reply.status, reply.headers)


async def _inbox(app_db, worker_db, tenant_id: str) -> None:
    try:
        await receipts.process_inbox(app_db, worker_db, tenant_id)
    except Exception:  # noqa: BLE001  said on the connection; the clock reads the folder again
        log.warning("folder not read after a notice", extra={"event": "inbox_failed"})


@router.post("/api/webhooks/dropbox/{token}")
async def dropbox_hook(token: str, request: Request, background: BackgroundTasks):
    """Dropbox wants an answer within seconds, so the folder is read after it."""
    found = await _hooked(request, "dropbox", token)
    reply = DropboxWebhookReceiver(found.values["app_secret"], lambda account: None).handle(dict(request.headers), await _hook_body(request))
    if reply.status != 200:
        raise HTTPException(reply.status, "not accepted")
    background.add_task(_inbox, *_dbs(request), found.tenant_id)
    return {"result": "received"}


# ---------------------------------------------------------------------------------------------- ads
class NewPlan(Body):
    policy: dict[str, int | bool] = Field(max_length=12)
    days: int = Field(default=ads.DEFAULT_DAYS, ge=1, le=90)
    #: Make this plan again every day, for a person to read. It is never applied by itself.
    daily: bool = False
    #: The limits and the daily tick the screen was showing. A screen left open would otherwise put old limits back without a word.
    was: dict[str, int | bool] | None = Field(default=None, max_length=12)


class Confirmed(Body):
    confirm: bool = False


class NewCampaign(Confirmed):
    name: str = Field(min_length=1, max_length=200)
    objective: str = Field(pattern=r"^OUTCOME_[A-Z_]+$")
    spend_cap: int = Field(gt=0)


class NewStatus(Confirmed):
    status: Literal["PAUSED", "ACTIVE"]


class NewCap(Confirmed):
    amount: int | None = Field(default=None, gt=0)
    remove: bool = False


def _object(object_id: str) -> str:
    if not object_id.isdigit() or len(object_id) > 32:
        raise HTTPException(404, "no such ad object")
    return object_id


def _from_first_month(plan: dict[str, Any] | None, principal: Principal) -> dict[str, Any] | None:
    """A plan adds up the days of its window, so one that starts before a limited key's first month is shown without its figures."""
    floor = access_rules.first_day(principal)
    if plan is None or floor is None or plan["since"] >= floor.isoformat():
        return plan
    withheld = "This plan reads days before %s, which this key does not see." % floor.strftime("%B %Y")
    return {**plan, "stats": [], "actions": [], "notes": [], "withheld": withheld}


@router.get("/api/ads")
async def ads_overview(request: Request, principal: Principal = Depends(requires("read:work"))):
    out = await ads.overview(request.app.state.db, principal.tenant_id, request.app.state.worker_db)
    return {**out, "plan": _from_first_month(out["plan"], principal)}


@router.post("/api/ads/plans", status_code=201)
async def new_plan(body: NewPlan, request: Request, principal: Principal = Depends(requires("write:work"))):
    app_db, worker_db = _dbs(request)
    if body.was is not None:
        found = await tools.load(worker_db, principal.tenant_id, "meta_ads")
        if found is not None and found.settings.get("policy"):
            held = {**found.settings["policy"], "daily": bool(found.settings.get("daily"))}
            sent = {**body.policy, "daily": body.daily}
            if any(key in held and held[key] != before and held[key] != sent.get(key) for key, before in body.was.items()):
                raise HTTPException(409, "The plan's limits were changed since you saw them. Check them and press Make a plan again.")
    with answered("Meta"):
        policy = ads.policy_from(dict(body.policy))
        plan = await ads.make_plan(app_db, worker_db, principal.tenant_id, policy, body.days, "person")
        await ads.set_daily(app_db, principal.tenant_id, policy, body.days, body.daily)
    return _from_first_month(plan, principal)


@router.post("/api/ads/plans/{plan_id}/apply")
async def apply_plan(plan_id: str, body: Confirmed, request: Request, principal: Principal = Depends(requires("write:ads"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        # applying a plan means reading it, and a key limited to later months is not shown one that reads earlier days
        if access_rules.first_day(principal):
            shown = (await ads.overview(app_db, principal.tenant_id))["plan"]
            if shown and shown["id"] == plan_id and "withheld" in _from_first_month(shown, principal):
                raise HTTPException(403, _from_first_month(shown, principal)["withheld"] + " It cannot be applied with this key.")
        return await ads.apply(app_db, worker_db, principal.tenant_id, _uuid(plan_id, "plan"), "key %s" % principal.key_id, body.confirm)


@router.post("/api/ads/campaigns")
async def new_campaign(body: NewCampaign, request: Request, principal: Principal = Depends(requires("write:ads"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        try:
            return await ads.create_campaign(app_db, worker_db, principal.tenant_id, "key %s" % principal.key_id, body.name, body.objective, body.spend_cap, body.confirm)
        except OutcomeUnknown:
            log.warning("a campaign got no answer", extra={"event": "vendor_no_answer"})
            # pressing again is safe here: one with this name is looked for before anything is created
            raise HTTPException(424, "Meta did not answer, so the campaign may or may not have been made. Press Create it paused again: one with this name is found "
                                     "first, so it is not made twice.") from None


@router.post("/api/ads/objects/{object_id}/status")
async def object_status(object_id: str, body: NewStatus, request: Request, principal: Principal = Depends(requires("write:ads"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        return await ads.change(app_db, worker_db, principal.tenant_id, "key %s" % principal.key_id, _object(object_id), "status", body.status, body.confirm)


@router.post("/api/ads/campaigns/{campaign_id}/spend-cap")
async def spend_cap(campaign_id: str, body: NewCap, request: Request, principal: Principal = Depends(requires("write:ads"))):
    if (body.amount is None) == (not body.remove):
        raise HTTPException(422, "Give an amount, or remove: true.")
    app_db, worker_db = _dbs(request)
    field, value = ("remove_spend_cap", "") if body.remove else ("spend_cap", str(body.amount))
    with answered("Meta"):
        return await ads.change(app_db, worker_db, principal.tenant_id, "key %s" % principal.key_id, _object(campaign_id), field, value, body.confirm)


# ---------------------------------------------------------------------------------------------- page comments
class RulesSeen(Body):
    rules: dict[str, Any]
    auto: bool


class Rules(Confirmed):
    rules: dict[str, Any]
    auto: bool = False
    seen: RulesSeen | None = None  # what the form showed; a save made from an older screen is refused


class Answer(Confirmed):
    action: Literal["reply", "hide", "delete", "leave"]
    text: str | None = Field(default=None, max_length=2000)


@router.get("/api/comments")
async def comments_overview(request: Request, everything: bool = Query(default=False, alias="all"), principal: Principal = Depends(requires("read:work"))):
    return await comments.overview(request.app.state.db, principal.tenant_id, everything)


@router.post("/api/comments/rules")
async def comment_rules(body: Rules, request: Request, principal: Principal = Depends(requires("write:connections"))):
    with answered("Meta"):
        await tools.need(request.app.state.worker_db, principal.tenant_id, "meta_page")
        if body.seen:
            held = await comments.overview(request.app.state.db, principal.tenant_id)
            if (body.seen.rules, body.seen.auto) != (held["rules"], held["auto"]):
                raise HTTPException(409, "The comment rules were changed since you saw them. Check them and save again.")
        return await comments.set_rules(request.app.state.db, principal.tenant_id, body.rules, body.auto, body.confirm)


@router.post("/api/comments/sweep")
async def comment_sweep(request: Request, principal: Principal = Depends(requires("write:work"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        return await comments.sweep(app_db, worker_db, principal.tenant_id)


@router.post("/api/comments/{comment_id}/resolve")
async def comment_resolve(comment_id: str, body: Answer, request: Request, principal: Principal = Depends(requires("write:work"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        return await comments.resolve(app_db, worker_db, principal.tenant_id, comment_id, body.action, body.text, body.confirm)


@router.post("/api/comments/{comment_id}/reopen")
async def comment_reopen(comment_id: str, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        return await comments.reopen(request.app.state.db, principal.tenant_id, comment_id)


@router.post("/api/comments/{comment_id}/unhide")
async def comment_unhide(comment_id: str, body: Confirmed, request: Request, principal: Principal = Depends(requires("write:work"))):
    app_db, worker_db = _dbs(request)
    with answered("Meta"):
        return await comments.unhide(app_db, worker_db, principal.tenant_id, comment_id, body.confirm)


@router.get("/api/webhooks/meta-page/{token}")
async def meta_page_verify(token: str, request: Request):
    found = await _hooked(request, "meta_page", token)
    reply = MetaWebhookReceiver(found.values["app_secret"], found.values["verify_token"], lambda comment: None).verify(dict(request.query_params))
    return Response(reply.body, reply.status, reply.headers)


@router.post("/api/webhooks/meta-page/{token}")
async def meta_page_hook(token: str, request: Request):
    found = await _hooked(request, "meta_page", token)
    new: list[Any] = []
    gone: list[str] = []
    reply = MetaWebhookReceiver(found.values["app_secret"], found.values["verify_token"], new.append, gone.append).handle(dict(request.headers), await _hook_body(request))
    if reply.status != 200:
        raise HTTPException(reply.status, "not accepted")
    if new:
        try:
            await comments.delivered(*_dbs(request), found.tenant_id, new)
        except Exception:  # noqa: BLE001  a 500 is how Meta is asked to send the batch again
            log.warning("comment delivery not handled", extra={"event": "comment_delivery_failed"})
            raise HTTPException(500, "not handled yet") from None
    if gone:
        await comments.removed(request.app.state.db, found.tenant_id, gone)
    return {"received": len(new)}


# ---------------------------------------------------------------------------------------------- disputes
class Store(Body):
    connection_id: str


class Facts(Store):
    dispute_id: str = Field(max_length=200)
    facts: dict[str, Any] = Field(max_length=12)
    was: dict[str, Any] | None = Field(default=None, max_length=12)  # what the screen showed for the facts being changed


@router.get("/api/disputes")
async def dispute_desk(request: Request, principal: Principal = Depends(requires("read:work"))):
    return await disputes.desk(request.app.state.db, principal.tenant_id)


@router.post("/api/disputes/refresh")
async def read_store_disputes(body: Store, request: Request, principal: Principal = Depends(requires("write:work"))):
    app_db, worker_db = _dbs(request)
    with answered("The store"):
        return await disputes.refresh(app_db, worker_db, request.app.state.connector_for, principal.tenant_id, _uuid(body.connection_id, "store"))


@router.post("/api/disputes/facts")
async def dispute_facts(body: Facts, request: Request, principal: Principal = Depends(requires("write:work"))):
    with answered():
        await disputes.add_facts(request.app.state.db, principal.tenant_id, _uuid(body.connection_id, "store"), body.dispute_id, dict(body.facts), body.was)
    return {"saved": True}
