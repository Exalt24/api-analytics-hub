"""First party event tracking: POST /api/events takes a batch from the browser SDK, and four GET routes read what was stored.

THE KEY IS IN THE BODY. The SDK posts `text/plain` JSON with `write_key` inside it, which is a "simple" cross origin request: no preflight, and `navigator.sendBeacon` (the only call that
survives a closing tab) cannot set an Authorization header anyway. The key is an ordinary api_key row with the role `collector`, looked up by hash by the same Authenticator as every
other route, and the tenant comes from that row and from nothing else. A write key sits in page source, so what it may do is kept small: add events, read nothing (app/api/auth.py).

ANSWERS. 200 with counts when at least one event was kept or was already stored; 422 when every event of the batch was refused; 400 when the body cannot be used at all; 401 for a key that
is unknown or revoked; 403 for a key whose role may not send events. A refused event never blocks its neighbours. A batch sent twice (the SDK retries after a lost answer) answers
`duplicates` the second time and stores nothing twice: the primary key is (tenant_id, event_id).

CORS. The answer carries Access-Control-Allow-Origin only for an origin listed in EVENTS_ALLOWED_ORIGINS (comma separated, `*` allowed): without it the SDK could send but never read the
status, and it needs the status to know whether to retry. There is no preflight route on purpose: the SDK sends a simple request (text/plain, no custom header), which a browser never preflights,
and the dashboard origin list in main.py, which does answer preflights, is left as it was.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from app import access_rules
from app.api.auth import Principal, requires
from app.events import analysis
from app.events.model import MAX_BODY_BYTES, BatchRefused, parse_body

router = APIRouter(prefix="/api/events")

#: The windows the reports offer, as for the KPI routes: an allow-list, not an open integer.
ALLOWED_WINDOWS = (7, 30, 90)
#: A hard cap on rows read for one report, so a busy tenant cannot make one request read the table.
MAX_ROWS = 200_000

INSERT = """
    insert into tracked_event (tenant_id, event_id, name, anonymous_id, user_id, occurred_at, page_path, channel, source, medium, campaign, click_id_kind, click_id, value_minor, currency, props)
    values ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16::jsonb)
    on conflict (tenant_id, event_id) do nothing
    returning 1
"""


def _cors(request: Request) -> dict[str, str]:
    allowed = [o.strip() for o in os.environ.get("EVENTS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    origin = request.headers.get("origin", "")
    if "*" in allowed:
        return {"Access-Control-Allow-Origin": "*"}
    if origin and origin in allowed:
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
    return {}


#: The built browser SDK (sdk/build.mjs), served by the hub so a site loads it from the same place it sends to.
SDK_FILE = Path(__file__).resolve().parents[2] / "sdk" / "dist" / "hub-events.js"


@router.get("/sdk.js")
async def sdk_script(request: Request) -> FileResponse:
    """No key: the file holds none, and a page's script tag cannot send one. A module script from another origin needs the CORS header."""
    return FileResponse(SDK_FILE, media_type="text/javascript", headers={**_cors(request), "Cache-Control": "public, max-age=300"})


@router.post("")
async def collect(request: Request) -> JSONResponse:
    headers = _cors(request)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return JSONResponse({"detail": "the body is over %d bytes" % MAX_BODY_BYTES}, status_code=400, headers=headers)
    body = await request.body()
    try:
        write_key, result = parse_body(body, now=datetime.now(timezone.utc))
    except BatchRefused as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400, headers=headers)
    try:
        principal: Principal = await request.app.state.authenticator.resolve(write_key)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)
    if not principal.may("write:events"):
        return JSONResponse({"detail": "this key may not send events"}, status_code=403, headers=headers)
    request.state.tenant_id = principal.tenant_id
    stored = 0
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        for e in result.accepted:
            row = await conn.fetchval(INSERT, principal.tenant_id, e.event_id, e.name, e.anonymous_id, e.user_id, e.occurred_at, e.page_path, e.channel, e.source, e.medium, e.campaign,
                                      e.click_id_kind, e.click_id, e.value_minor, e.currency, json.dumps(e.props))
            stored += 1 if row else 0
    out = {"stored": stored, "duplicates": len(result.accepted) - stored, "rejected": result.rejected}
    return JSONResponse(out, status_code=422 if not result.accepted else 200, headers=headers)


async def _rows(request: Request, principal: Principal, days: int) -> list[analysis.Row]:
    if days not in ALLOWED_WINDOWS:
        raise HTTPException(status_code=422, detail="days must be one of %s" % ", ".join(str(d) for d in ALLOWED_WINDOWS))
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        records = await conn.fetch(
            # over the cap it is the oldest that are left out: a report without today's sales reads as no sales
            "select * from (select event_id, name, anonymous_id, user_id, occurred_at, channel, source, medium, campaign, click_id, value_minor, currency from tracked_event "
            "where occurred_at > now() - make_interval(days => $1::int) and ($3::date is null or occurred_at >= $3::date::timestamp at time zone 'UTC') "
            "and props->>'test' is distinct from 'true' "  # a test order is not a sale""
            "order by occurred_at desc, event_id desc limit $2) newest order by occurred_at, event_id", days, MAX_ROWS, access_rules.first_day(principal))
    return analysis.rows_from_records(records)


def _answer(rows: list[analysis.Row], body: dict) -> dict:
    """`body`, saying so when the window held more events than one report reads."""
    return {**body, "only_newest_events": MAX_ROWS} if len(rows) >= MAX_ROWS else body


@router.get("/attribution")
async def attribution(request: Request, model: str = Query("last_touch"), days: int = Query(30), principal: Principal = Depends(requires("read:events"))):
    if model not in analysis.MODELS:
        raise HTTPException(status_code=422, detail="model must be one of %s" % ", ".join(analysis.MODELS))
    rows = await _rows(request, principal, days)
    return _answer(rows, {"model": model, "window_days": days, "channels": analysis.attribute(rows, model)})


@router.get("/funnel")
async def funnel(request: Request, steps: str = Query(..., description="comma separated event names, in order"), days: int = Query(30), principal: Principal = Depends(requires("read:events"))):
    names = [s.strip() for s in steps.split(",") if s.strip()]
    if not 2 <= len(names) <= 8:
        raise HTTPException(status_code=422, detail="a funnel has two to eight steps")
    rows = await _rows(request, principal, days)
    return _answer(rows, {"window_days": days, "steps": analysis.funnel(rows, names)})


@router.get("/churn")
async def churn(request: Request, days: int = Query(90), inactive_days: int = Query(30, ge=7, le=90), principal: Principal = Depends(requires("read:events"))):
    rows = await _rows(request, principal, days)
    return _answer(rows, {"inactive_days": inactive_days, "channels": analysis.churn(rows, datetime.now(timezone.utc), inactive_days=inactive_days)})


@router.get("/revenue")
async def revenue(request: Request, days: int = Query(90), principal: Principal = Depends(requires("read:events"))):
    rows = await _rows(request, principal, days)
    return _answer(rows, {"window_days": days, "channels": analysis.revenue_per_person(rows)})
