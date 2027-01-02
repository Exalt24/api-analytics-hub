"""The monthly report as an HTTP call, so a scheduler that cannot run a command can still run it.

`POST /api/reports/monthly` builds the month's deck for the caller's tenant (the tenant comes from the API key, never
from the request, as everywhere in this service) and answers with a short description of it. `GET
/api/reports/monthly/{month}/deck` returns the deck itself, and `POST .../delivered` records that the message carrying it
went out. This is the call an n8n HTTP Request node makes (n8n/monthly_report.workflow.json), and the same call is what a
Make scenario or a Zap would make; nothing here knows or says which of them is calling.

IDEMPOTENT BY KEY. The caller sends an `Idempotency-Key` header, one key for one tenant and one month. The first call
with a key builds the deck and keeps it; a second call with the same key, a minute or a week later, answers with the
stored deck and `"status": "replayed"` and builds nothing, and says whether the message was already delivered, so a caller
that checks that flag sends nothing twice. Two calls at the same moment are arbitrated by the database: one builds, the
other gets 409 with `Retry-After`. The key for another month is refused with 422, so a key can never mean two reports.

STATUSES. 200 built or replayed. 400 a month or key that is not well formed (and 422 for a body that is not an object). 401 and 403 as
everywhere. 404 no deck for that month. 409 the same key is being built right now. 422 the report cannot honestly be produced, with the
reason in `detail`: no store connection, two stores and none named, two currencies in a month. 500 anything else, which says
nothing about the cause: the log has it.
"""
from __future__ import annotations

import logging
import os
import smtplib
import tempfile
import time
from datetime import date, timedelta
from email.message import EmailMessage
from pathlib import Path

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app import access_rules, outside
from app.pasted import pasted
from app.api.auth import Principal, requires
from app.report.adspend import MAX_DAYS, to_dict
from app.report.adspend_service import load_view
from app.report.monthly import ReportError, month_bounds, previous_month
from app.report.schedule import MailNotSet, MaybeSent, behind, month_before, month_name, plain_reason, smtp_sender
from app.report.runs import KEY_RE, KeyReused, RunInProgress, StoredRun, build, claim, latest_deck, mark_delivered, parse_month
from app.report.service import PAID_PLATFORMS, STORE_PLATFORMS, generate, load_inputs, month_stores

log = logging.getLogger("hub")
router = APIRouter()

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


class MonthlyRequest(BaseModel):
    month: str = Field(description="YYYY-MM, the month to report")
    #: Treats this date as today, for a backfill or a demo. Omitted, today is the UTC date, as for the command line.
    as_of: date | None = None
    #: Name a connection when the tenant has more than one of that kind; the key decides the tenant, never these.
    connection_id: str | None = None
    web_connection_id: str | None = None
    paid_connection_id: str | None = None
    search_connection_id: str | None = None


def _body(run: StoredRun, key: str, state: str) -> dict:
    return {
        "status": state,
        "idempotency_key": key,
        "month": run.month,
        "slides": run.slides,
        "sources": run.sources,
        "sha256": run.sha256,
        "bytes": len(run.deck or b""),
        "insights": run.insights_source,
        "narrative": run.narrative,
        "delivered": run.delivered,
    }


def _compares_past_the_key(principal: Principal, month: str) -> bool:
    """Whether the deck of `month` compares it with a month before this key's first one."""
    floor = access_rules.first_day(principal)
    return floor is not None and floor > date(*previous_month(*parse_month(month)), 1)


def _refuse_comparison(principal: Principal, month: str) -> None:
    """A built deck is kept and answered to any key of the account, and it holds the month before: a key that may not see that month is refused it."""
    if _compares_past_the_key(principal, month):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This key sees reports from %s on, and this deck compares that month with %s. Download it on the Reports page, which leaves the earlier month out."
                            % (month_name(month), month_name("%04d-%02d" % previous_month(*parse_month(month)))))


@router.post("/api/reports/monthly")
async def monthly_report(
    body: MonthlyRequest,
    request: Request,
    principal: Principal = Depends(requires("write:report")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if not idempotency_key or not KEY_RE.match(idempotency_key):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="send an Idempotency-Key header of 8 to 128 letters, digits and : _ . @ -")
    try:
        parse_month(body.month)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    access_rules.require(principal, access_rules.READ_REPORT, month=body.month)
    _refuse_comparison(principal, body.month)
    db = request.app.state.db
    try:
        state, run = await claim(db, principal.tenant_id, idempotency_key, body.month)
    except RunInProgress as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc), headers={"Retry-After": "5"}) from None
    except KeyReused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if state == "done":
        return _body(run, idempotency_key, "replayed")
    named = {k: v for k, v in (("connection_id", body.connection_id), ("web_connection_id", body.web_connection_id),
                               ("paid_connection_id", body.paid_connection_id), ("search_connection_id", body.search_connection_id)) if v}
    try:
        run = await build(db, principal.tenant_id, idempotency_key, body.month, as_of=body.as_of, **named)
    except ReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except Exception:  # noqa: BLE001 - the run is already marked failed; say nothing about the cause to the caller
        log.exception("monthly report failed", extra={"event": "report_failed", "tenant_id": principal.tenant_id})
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="the report could not be built") from None
    return _body(run, idempotency_key, "created")


@router.get("/api/reports/monthly/{month}/deck")
async def monthly_deck(month: str, request: Request, principal: Principal = Depends(requires("read:report"))):
    try:
        parse_month(month)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    access_rules.require(principal, access_rules.DOWNLOAD_REPORT, month=month)
    run = await latest_deck(request.app.state.db, principal.tenant_id, month)
    if run is None or run.deck is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no report has been built for that month")
    _refuse_comparison(principal, month)
    return Response(run.deck, media_type=PPTX, headers={
        "Content-Disposition": 'attachment; filename="monthly_report_%s.pptx"' % month, "X-Report-Sha256": run.sha256 or ""})


async def _stores(conn, month: str) -> list[dict]:
    """The stores with a deck of `month`, in the order the monthly email takes them: the connected ones, and a disconnected one with saved figures in the month."""
    first, end = month_bounds(*parse_month(month))
    return [{"connection_id": str(r["id"]), "name": r["label"]} for r in await month_stores(conn, first, end)]


async def _with_figures(conn, month: str, stores: list[dict]) -> list[dict]:
    """Those of `stores` that have saved figures in `month`: a store connected since is not part of that month."""
    first, end = month_bounds(*parse_month(month))
    held = {str(r["connection_id"]) for r in await conn.fetch("select distinct connection_id from metric_snapshot where observed_on >= $1 and observed_on < $2", first, end)}
    return [s for s in stores if s["connection_id"] in held]


async def _never_read(conn, month: str, today: date, said: str) -> list[str]:
    """The accounts the sent report was short of (`said` names them) that have since been disconnected: their missing days were never read and are not going to be."""
    first, end = month_bounds(*parse_month(month))
    rows = await conn.fetch(
        "select coalesce(c.display_name, c.external_account) as label from platform_connection c join sync_run r on r.connection_id = c.id and r.status in ('succeeded', 'partial') "
        "where c.status = 'revoked' and c.platform = any($1::text[]) group by c.id having max(least(r.finished_at::date, r.window_end + 1)) < least($2::date, $3::date) order by 1",
        list(STORE_PLATFORMS) + list(PAID_PLATFORMS), end, today - timedelta(days=1))
    return [r["label"] for r in rows if r["label"] in said]


@router.get("/api/reports/monthly/{month}/download")
async def monthly_download(month: str, request: Request, connection_id: str | None = None, fresh: bool = False,
                           principal: Principal = Depends(requires("read:report"))):
    """The deck a person asks for on the Reports page, one store at a time.

    The copy that went out when one has; otherwise one built now from the figures held, so it is never what an earlier press saw. Nothing is recorded, so the monthly
    email still builds and sends its own. Only a key that may build a report gets one that has not gone out."""
    try:
        year, mon = parse_month(month)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    access_rules.require(principal, access_rules.DOWNLOAD_REPORT, month=month)
    db = request.app.state.db
    async with db.tenant(principal.tenant_id) as conn:
        stores = await _stores(conn, month)
        ids = [s["connection_id"] for s in stores]
        if connection_id is None and len(ids) > 1:
            held = await _with_figures(conn, month, stores)
            if len(held) == 1:
                connection_id = held[0]["connection_id"]
        if connection_id is None and len(ids) > 1:
            raise HTTPException(status_code=422, detail="Choose which store's deck to download.")
        if connection_id is not None and connection_id not in ids:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such store")
        single = "schedule:%s:%s" % (principal.tenant_id, month)
        keys = ["%s:%s" % (single, connection_id or (ids[0] if ids else ""))] + ([single] if len(ids) < 2 else [])
        # with one store, a deck another caller built and marked as delivered is that store's too
        # `fresh` asks for one from the figures held now, when the copy that went out was short
        deck = None if fresh and principal.may("write:report") else await conn.fetchval("select deck from report_run where month = $1 and status = 'done' and delivered_at is not null and "
                                   "(idempotency_key = any($2::text[]) or ($3 and idempotency_key not like 'schedule:%')) order by delivered_at desc limit 1",
                                   month, keys, len(ids) < 2)
    # the copy that went out compares with the month before, so a key that may not see that month is given one built without it
    held_back = _compares_past_the_key(principal, month)
    if deck is None and not principal.may("write:report"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no report has been built for that month")
    if deck is None or held_back:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path, _, _ = await generate(db, principal.tenant_id, year, mon, Path(tmp) / "deck.pptx", as_of=None, connection_id=connection_id,
                                            floor=access_rules.first_day(principal) if held_back else None)
                deck = Path(path).read_bytes()
        except ReportError as exc:
            raise HTTPException(status_code=422, detail="No deck for %s: %s." % (month_name(month), plain_reason(exc, month))) from None
    return Response(bytes(deck), media_type=PPTX, headers={"Content-Disposition": 'attachment; filename="monthly_report_%s.pptx"' % month})


@router.get("/api/reports/monthly/{month}/stores")
async def monthly_stores(month: str, request: Request, principal: Principal = Depends(requires("read:report"))):
    """The stores with a deck of an earlier month, which need not be the ones connected now."""
    try:
        parse_month(month)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    access_rules.require(principal, access_rules.DOWNLOAD_REPORT, month=month)
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        return {"decks": await _with_figures(conn, month, await _stores(conn, month))}


@router.post("/api/reports/monthly/{month}/delivered")
async def monthly_delivered(month: str, request: Request, principal: Principal = Depends(requires("write:report"))):
    try:
        parse_month(month)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    found, already = await mark_delivered(request.app.state.db, principal.tenant_id, month)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no report has been built for that month")
    return {"month": month, "delivered": True, "already_delivered": already}


class Schedule(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
    day_of_month: int = Field(default=1, ge=1, le=28)
    enabled: bool = True

    # an address pasted from a chat can carry a mark nobody sees, and the mail server then refuses it every month
    @field_validator("email", mode="before")
    @classmethod
    def _without_marks(cls, value: object) -> object:
        return pasted(value) if isinstance(value, str) else value


class Seen(BaseModel):
    email: str
    day_of_month: int
    enabled: bool


class ScheduleChange(Schedule):
    #: The setting the page showed, null when it showed none. Left out by a caller with no screen, which then saves whatever is stored.
    seen: Seen | None = None


def _mail_set() -> bool:
    return bool(os.environ.get("SMTP_HOST") and os.environ.get("SMTP_FROM"))


@router.get("/api/reports/schedule")
async def get_schedule(request: Request, principal: Principal = Depends(requires("read:report"))):
    """The account's monthly email (migrations/036, sent by scripts/send_monthly_reports.py): the setting, the last month that went out, and whether this server can send."""
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            row = await conn.fetchrow("select email, day_of_month, enabled from report_schedule")
            last = await conn.fetchval("select max(month) from report_run where delivered_at is not null")
            today = await conn.fetchval("select current_date")
            connected = await conn.fetchval("select count(*) from platform_connection where status = 'active' and platform = any($1::text[])", list(STORE_PLATFORMS))
            # the page offers the deck of the month just ended
            decks = await _stores(conn, month_before(today))
    except asyncpg.UndefinedTableError:
        return {"available": False, "mail_set": _mail_set(), "schedule": None, "last_sent": None, "stores": 0, "decks": [], "problem": None}
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            kept = await conn.fetchrow("select problem, problem_month from report_schedule where enabled")
    except asyncpg.UndefinedColumnError:
        kept = None
    problem, stale_month = (kept["problem"], None) if kept else (None, None)
    if problem:
        # a month that could not go out is said first, and what is said about one that went follows it
        head, found, tail = problem.partition("for three months. ")
        head, tail = (head + found, tail) if found else ("", problem)
        if " went out. " in tail and "No report for" not in tail:
            month = kept["problem_month"]
            async with request.app.state.db.tenant(principal.tenant_id) as conn:
                lost = await _never_read(conn, month, today, tail)
                decks_then = await _stores(conn, month)
            if lost:
                # one already disconnected when the report was sent is not said to have been disconnected since
                then = all("%s is disconnected." % label in tail for label in lost)
                verb = ("is" if len(lost) == 1 else "are") if then else ("has since been" if len(lost) == 1 else "have since been")
                tail = ("The %s report went out before everything was read, so the copy sent is short. %s %s disconnected, so the missing days were never read. "
                        "Connect %s again and run a sync to fill them." % (month_name(month), " and ".join(lost), verb, "it" if len(lost) == 1 else "them"))
            elif await _read_since(request.app.state.db, principal.tenant_id, month, decks_then):
                said = "The %s report went out before everything was read, so the copy sent is short. It has been read since: " % month_name(month)
                # a key that cannot build a deck is only ever given the copy that was sent
                if principal.may("write:report"):
                    stale_month = month
                    tail = said + "download the corrected deck and send it yourself, as it is not sent again."
                else:
                    tail = said + "someone with an admin or operator key can download the corrected deck and send it."
        problem = head + tail
    stale_decks: list[dict] = []
    if stale_month:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            stale_decks = await _with_figures(conn, stale_month, await _stores(conn, stale_month))
    return {"available": True, "mail_set": _mail_set(), "schedule": None if row is None else dict(row), "last_sent": last, "stores": connected, "decks": decks,
            "problem": problem, "stale_month": stale_month, "stale_decks": stale_decks}


async def _read_since(db, tenant_id: str, month: str, stores: list[dict]) -> bool:
    """Nothing the sent report of `month` was short of is still unread."""
    async with db.tenant(tenant_id) as conn:
        if await behind(conn, month, await conn.fetchval("select current_date"), []):
            return False
    year, mon = parse_month(month)
    for connection_id in [s["connection_id"] for s in stores] or [None]:
        try:
            if (await load_inputs(db, tenant_id, year, mon, connection_id)).stopped:
                return False
        except ReportError:
            return False
    return True


def _may_mail_decks(principal: Principal) -> None:
    """The monthly email sends the client's deck to whatever address is saved, so saving or testing it takes what downloading that deck takes."""
    month = month_before(date.today())
    access_rules.require(principal, access_rules.DOWNLOAD_REPORT, month=month)
    if _compares_past_the_key(principal, month):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This key sees reports from %s on, and the deck that is mailed now compares that month with %s, so it cannot change or test the monthly email."
                            % (month_name(month), month_name("%04d-%02d" % previous_month(*parse_month(month)))))


@router.post("/api/reports/schedule")
async def put_schedule(body: ScheduleChange, request: Request, principal: Principal = Depends(requires("write:report"))):
    _may_mail_decks(principal)
    try:
        async with request.app.state.db.tenant(principal.tenant_id) as conn:
            if "seen" in body.model_fields_set:
                # held until the save, so that two pages saving at once are taken one after the other
                row = await conn.fetchrow("select email, day_of_month, enabled from report_schedule for update")
                # a save equal to what is stored is let through: the answer to the first one may have been lost
                held = None if row is None else dict(row)
                if held != (None if body.seen is None else body.seen.model_dump()) and held != body.model_dump(exclude={"seen"}):
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                        detail="The monthly email was changed since this page was read, so nothing was saved. It is shown as it is now.")
            await conn.execute("""insert into report_schedule (tenant_id, email, day_of_month, enabled) values ($1::uuid, $2, $3, $4)
                                  on conflict (tenant_id) do update set email = excluded.email, day_of_month = excluded.day_of_month,
                                  enabled = excluded.enabled, updated_at = now()""", principal.tenant_id, body.email, body.day_of_month, body.enabled)
    except asyncpg.UndefinedTableError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="The monthly email is not available on this server yet: its database needs migration 036. Nothing was saved.") from None
    return body.model_dump(exclude={"seen"})


#: When each account last asked for a test message (this process's clock), so the button cannot be used to flood an address.
_TESTED: dict[str, float] = {}
TEST_EVERY_SECONDS = 60.0


@router.post("/api/reports/schedule/test")
async def test_schedule(request: Request, principal: Principal = Depends(requires("write:report"))):
    """One short message to the saved address, so a mistyped address or a mail fault is found now and not on the day the report is due."""
    _may_mail_decks(principal)
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        email = await conn.fetchval("select email from report_schedule")
        account = await conn.fetchval("select name from tenant")
        stores = await _stores(conn, month_before(await conn.fetchval("select current_date")))
    if not email:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Save an address first.")
    if time.monotonic() - _TESTED.get(principal.tenant_id, -TEST_EVERY_SECONDS) < TEST_EVERY_SECONDS:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="A test was sent less than a minute ago. Look for it, then try again.")
    message = EmailMessage()
    message["To"] = email
    message["Subject"] = "%s: test of the monthly report email" % account
    # a test that arrives must not promise a report this account cannot be sent
    then = ("The report itself is sent once a month to this address." if stores else
            "No report is sent yet: it is made from the sales of Shopify, Lazada, Shopee or TikTok Shop, and none is connected to this account.")
    message.set_content("This is a test of the monthly report email of %s. %s\n" % (account, then))
    try:
        send = smtp_sender()
        _TESTED[principal.tenant_id] = time.monotonic()
        await outside.run("mail", send, message)
    except MaybeSent:
        raise HTTPException(424, "The mail server stopped answering, so the test may or may not have arrived. Check the inbox before sending another.")
    except MailNotSet:
        _TESTED.pop(principal.tenant_id, None)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This server cannot send mail yet.") from None
    except (OSError, smtplib.SMTPException):
        # nothing left, so the next press tries again and is not told that a test was sent
        _TESTED.pop(principal.tenant_id, None)
        raise HTTPException(status_code=status.HTTP_424_FAILED_DEPENDENCY, detail="The mail server could not be reached or did not accept the message.") from None
    return {"sent_to": email}


@router.get("/api/reports/ad-spend")
async def ad_spend(start: date, end: date, request: Request, principal: Principal = Depends(requires("read:report"))):
    """Cost per conversion by ad platform and by week for [start, end), with the shop's booked jobs. Reads stored snapshots only.

    The window is half open and at most MAX_DAYS long (400 otherwise). 422 when the stored data cannot honestly produce it: no ad
    connection, two currencies inside one account's window, two shop connections.
    """
    if end <= start or (end - start).days > MAX_DAYS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end must be after start and at most %d days later" % MAX_DAYS)
    access_rules.require(principal, access_rules.READ_REPORT, month=start.strftime("%Y-%m"))
    try:
        view = await load_view(request.app.state.db, principal.tenant_id, start, end)
    except ReportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return to_dict(view)
