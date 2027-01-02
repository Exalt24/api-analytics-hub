"""The read API and the Sync Now trigger.

THE RULE THIS SERVICE EXISTS TO KEEP: no endpoint here calls an external platform
to answer a page load. Every read is a query against stored snapshots. Sync Now is
the single exception and it does not return data, it starts the same job the
scheduler runs, so there is one code path rather than a fast one for humans and a
careful one for cron.

TENANT ISOLATION IS NOT IMPLEMENTED HERE, and that is the point. The route asks the
authenticator who the caller is, opens a transaction scoped to that tenant, and
writes no tenant filter of its own. The filtering is the database's job through row
level security, so a forgotten WHERE clause in this file cannot leak anything.
"""
from __future__ import annotations

import hmac
import asyncio
import contextlib
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from functools import partial

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import access_rules
from app.jobs import hitl
from app.api.access import router as access_router
from app.api.automations import router as automations_router
from app.api.auth import Authenticator, Principal, requires
from app.api.esign import router as esign_router
from app.api.events import router as events_router
from app.api.inventory import router as inventory_router
from app.api.jobs import build_jobs_runtime, close_jobs_runtime, router as jobs_router
from app.api.portal import build_portal_runtime, close_portal_runtime, router as portal_router
from app.api.stripe_webhook import build_stripe_webhook_runtime, close_stripe_webhook_runtime, router as stripe_webhook_router
from app.api.reports import router as reports_router
from app.api.platforms import router as platforms_router
from app.api.shopify_webhook import router as shopify_webhook_router
from app.api.sms import router as sms_router
from app.api.search import router as search_router
from app.api.social import router as social_router
from app.api import refused
from app.api.unsavable import RefuseUnsavable
from app.connectors.base import Connector
from app.smsgate import service as sms_service
from app.social import service as social_service
from app.connectors.registry import registry
from app.connectors.stored import Unreadable, keep_rotated, stored_connector
from app.db import Database, fetch_kpis, fetch_kpis_before, fetch_kpis_between, latest_runs
from app.health import read_gauges
from app.obs import Metrics, configure_logging, new_request_id
from app.report.service import STORE_PLATFORMS
from app.automations.clock import run_all
from app.sync.clock import recovered, restart
from app.sync.clock import LONGEST_HAND_DAYS, SAMPLE_ACCOUNT
from app.sync.runner import SyncRunner

#: Every platform whose sales the dashboard sums: the report's stores, and Amazon, whose days can still be filling in.
SALES_PLATFORMS = (*STORE_PLATFORMS, "amazon_sp_api")

log = logging.getLogger("hub")

#: The windows the dashboard offers. An allow-list rather than an integer, because
#: an open `days` parameter is an invitation to scan the whole table, and every
#: value here is one the product actually shows.
ALLOWED_WINDOWS = (7, 30, 90)


def month_range(month: str, today: date) -> tuple[date, date, date]:
    """(first day, first day of the next month, first day of the month before) for `YYYY-MM`. A month that has not started is refused, as is anything else."""
    found = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", month)
    if not found or int(found[1]) < 2000:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be written YYYY-MM")
    start = date(int(found[1]), int(found[2]), 1)
    if start > today:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="that month has not started")
    return start, (start + timedelta(days=32)).replace(day=1), (start - timedelta(days=1)).replace(day=1)


class KpiPoint(BaseModel):
    observed_on: date
    metric_key: str
    value_numeric: int
    currency: str | None = None


class MetricInfo(BaseModel):
    label: str
    unit: str
    kind: str


class DisconnectedStore(BaseModel):
    label: str
    last: date


class LateFigure(BaseModel):
    """A figure of the month shown that an account reports only from part way through it, so its total there is not the whole month's."""

    metric_key: str
    label: str
    first: date
    accounts: list[str]


class KpiResponse(BaseModel):
    window_days: int
    #: Explicitly stated so the client never has to infer whether a gap means zero
    #: sales or a metric this connection is not permitted to read.
    metrics: list[str]
    #: Name, unit and kind of every metric in `points`, so a platform's own figures are drawn without the page knowing them by name.
    catalog: dict[str, MetricInfo] = {}
    points: list[KpiPoint]
    #: When the figures shown were last synced, so the UI can show how stale they
    #: are instead of implying they are live. With every connection chosen it is
    #: the OLDEST of their latest syncs, so one store that stopped is not hidden
    #: behind another that did not.
    last_synced_at: str | None = None
    #: The day the database calls today. Its figures are not complete yet.
    today: date | None = None
    #: The days before the window, as far back again as it is long, to compare it with.
    earlier_points: list[KpiPoint] = []
    #: The first day anything is stored for, so a month the figures begin part way through is not read or compared as a whole one.
    history_from: date | None = None
    #: The first day the store's own figures begin. On all connections the ads can reach further back, and sales are compared only over days the store has.
    store_from: date | None = None
    #: The stores that begin on `store_from`, when there is more than one store to tell them apart from.
    store_from_names: list[str] = []
    #: The first day at least one store has not been read in full. It and the days after it are not compared.
    read_to: date | None = None
    #: The stores not read in full from `read_to` on, when there is more than one store.
    read_to_names: list[str] = []
    #: For a calendar month, the figures an account began part way through it. The same accounts the monthly report names.
    late: list[LateFigure] = []
    #: Disconnected stores whose sales end inside the days shown, beside a store that is still connected.
    disconnected: list[DisconnectedStore] = []
    #: Connected stores never read yet, on all connections beside stores that have figures: the totals do not include them.
    unread_stores: list[str] = []


class SyncRequest(BaseModel):
    connection_id: str
    days: int = 7


#: Seconds between two looks at what is due while the server is awake.
CLOCK_SECONDS = 60
#: A text and the answer to a STOP should not wait a minute.
TEXT_SECONDS = 5


async def _clock_loop(run, seconds: float | None = None) -> None:
    while True:
        try:
            await run()
        except Exception:  # noqa: BLE001  the database blinked; the next look tries again
            log.exception("sync clock failed", extra={"event": "sync_clock_failed"})
        await asyncio.sleep(CLOCK_SECONDS if seconds is None else seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    db = Database()
    await db.connect()
    app.state.db = db
    # A second, small pool in the cross-tenant worker role, used only for the sync gauges. The request pool stays app_request, which cannot become sync_worker.
    worker_db = Database(role=os.environ.get("DATABASE_WORKER_ROLE", "sync_worker"), min_size=1, max_size=2)
    await worker_db.connect()
    app.state.worker_db = worker_db
    app.state.metrics = Metrics()
    app.state.authenticator = Authenticator(db)
    app.state.jobs = await build_jobs_runtime(db)
    app.state.portal = await build_portal_runtime(db)
    app.state.stripe_webhooks = await build_stripe_webhook_runtime(db)
    # One clock for the webhook, the timer route and the loop, so there is one path to a scheduled sync.
    # texting is on when the server names an SMSC link; the same clock that syncs also sends the outbox
    links = sms_service.providers_from_env()
    app.state.sms = sms_service.Gateway(worker_db, links, accounts=db) if links else None

    app.state.connector_for = _connector
    sync_and_flows = partial(run_all, worker_db, db, _connector)

    async def publish():
        try:
            await social_service.publish_due(worker_db)
        except Exception:  # noqa: BLE001  a publishing fault must not stop the syncs
            log.exception("social pass failed", extra={"event": "social_pass_failed"})

    # an async def, not a lambda: a background task awaits only what it can see is a coroutine function
    async def turn():
        # side by side, so that a post never waits for a vendor that is slow to answer a sync or a flow
        outcomes, _ = await asyncio.gather(sync_and_flows(), publish())
        if app.state.sms is not None:
            try:
                await app.state.sms.run()
            except Exception:  # noqa: BLE001  a texting fault must not stop the syncs
                log.exception("sms pass failed", extra={"event": "sms_pass_failed"})
        if app.state.jobs is not None:
            try:
                await hitl.sweep(worker_db, db, submit=app.state.jobs.submit)
            except Exception:  # noqa: BLE001  a stale application run must not stop the syncs
                log.exception("jobs sweep failed", extra={"event": "jobs_sweep_failed"})
        return outcomes

    app.state.run_due = turn
    loops = []
    if os.environ.get("SYNC_CLOCK") == "1":
        loops.append(asyncio.create_task(_clock_loop(app.state.run_due, CLOCK_SECONDS)))
        # the next turn starts only when this one ends, so posts are also looked for on their own
        loops.append(asyncio.create_task(_clock_loop(publish, CLOCK_SECONDS)))
        if app.state.sms is not None:
            loops.append(asyncio.create_task(_clock_loop(app.state.sms.run, TEXT_SECONDS)))
    try:
        yield
    finally:
        for task in loops:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if app.state.sms is not None:
            await app.state.sms.close()
        await close_stripe_webhook_runtime(app.state.stripe_webhooks)
        await close_portal_runtime(app.state.portal)
        await close_jobs_runtime(app.state.jobs)
        await worker_db.close()
        await db.close()


app = FastAPI(title="api-analytics-hub", version="0.1.0", lifespan=lifespan)
app.include_router(access_router)
app.include_router(reports_router)
app.include_router(esign_router)
app.include_router(events_router)
app.include_router(jobs_router)
app.include_router(inventory_router)
app.include_router(portal_router)
app.include_router(stripe_webhook_router)
app.include_router(shopify_webhook_router)
app.include_router(platforms_router)
app.include_router(sms_router)
app.include_router(search_router)
app.include_router(social_router)
app.include_router(automations_router)
app.add_exception_handler(refused.Refused, refused.answer)

# The innermost of the three, so its refusal still carries the allow-origin header and is counted.
app.add_middleware(RefuseUnsavable)


# Registered BEFORE CORS so it sits inside it: a fault nobody handled becomes an answer that still carries the allow-origin header. Without that header the browser throws
# the 500 away and the page tells the visitor to check their own connection.
@app.middleware("http")
async def answer_faults(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:  # noqa: BLE001 - whatever broke, the caller is told the server failed
        log.exception("unhandled error", extra={"event": "unhandled_error", "method": request.method})
        return JSONResponse(status_code=500, content={"detail": "the server could not answer"})


# Locked to the configured dashboard origin. A wildcard with credentials is
# rejected by browsers anyway, and a wildcard without them still lets any page on
# the internet read responses from a token-bearing extension or proxy.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.environ.get("DASHBOARD_ORIGIN", "").split(",") if o],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
    # the dashboard saves a certificate under the name this header carries
    expose_headers=["Content-Disposition"],
)


@app.middleware("http")
async def observe(request: Request, call_next):
    """One log line and one metric observation per request. Registered after CORS so it is the outer layer and sees every response, preflights included.

    The route is the TEMPLATE (`/api/kpis`), never the raw path, so a path with an id in it cannot create one metric series per id or put an id in a log.
    An exception that escapes a handler is still counted, as a 500, before it propagates.
    """
    started = time.perf_counter()
    request_id = new_request_id(request.headers.get("x-request-id"))
    code = 500
    try:
        response = await call_next(request)
        code = response.status_code
        response.headers["x-request-id"] = request_id
        return response
    finally:
        seconds = time.perf_counter() - started
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        metrics = getattr(request.app.state, "metrics", None)
        if metrics is not None:
            metrics.observe(request.method, route, code, seconds)
        log.info("request", extra={"event": "request", "request_id": request_id, "method": request.method, "route": route, "status": code,
                                   "duration_ms": round(seconds * 1000, 1), "tenant_id": getattr(request.state, "tenant_id", None)})


@app.get("/metrics")
async def metrics_page(request: Request):
    """Prometheus text format. Request counters are per process; the sync gauges are read from the database at scrape time.

    A database failure does not become a 500 and does not become zeros: the page still serves the counters and says `hub_scrape_ok 0`, so an alert on that line fires
    while a chart of the other series stays honest. No tenant-scoped value is labelled with a tenant, and no credential is selected.
    """
    token = os.environ.get("METRICS_TOKEN")
    if token and not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + token):
        return Response(status_code=401)
    gauges = None
    ok = True
    try:
        gauges = await read_gauges(request.app.state.worker_db)
    except Exception as exc:  # noqa: BLE001
        ok = False
        log.error("metrics scrape could not read the database", extra={"event": "scrape_failed"}, exc_info=(type(exc), exc, None))
    return Response(request.app.state.metrics.render(gauges, ok), media_type="text/plain; version=0.0.4")


@app.get("/health")
async def health():
    """Liveness only. Deliberately does NOT touch the database.

    A health check that queries Postgres turns a slow database into a restart
    loop, and a health check that returns 200 while the database is unreachable
    is the thing that made a green deploy look fine with an empty dashboard. The
    honest split is: this says the process is up, /ready says it can serve.
    """
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    try:
        async with app.state.db.unscoped() as conn:
            await conn.fetchval("select 1")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database unreachable: %s" % type(exc).__name__,
        )
    return {"status": "ready"}


@app.get("/api/me")
async def me(principal: Principal = Depends(requires("read:kpis"))):
    """The role of the key, so the dashboard can offer only what it may do, and the account it opens, so the page can say whose figures it shows."""
    async with app.state.db.tenant(principal.tenant_id) as conn:
        tenant = await conn.fetchrow("select name, slug from tenant")
    return {"role": principal.role.value, "account": tenant["name"] if tenant else None, "slug": tenant["slug"] if tenant else None, "downloads": principal.downloads,
            "reports_from": principal.reports_from}


async def _late_figures(conn, start: date, end: date, began: date | None, connection_id: str | None) -> list[LateFigure]:
    """The figures of the month [start, end) that an account reports only from part way through it, as web/lib/report/data.ts works them out for the exports. An
    account is read from the first day it has a figure for or a successful sync asked about. What begins with the stored figures themselves is said elsewhere."""
    rows = await conn.fetch(
        "with read_from as (select s.connection_id, least(min(s.observed_on), (select min(r.window_start) from sync_run r where r.connection_id = s.connection_id "
        "and r.status in ('succeeded', 'partial'))) as first from metric_snapshot s where $3::uuid is null or s.connection_id = $3::uuid group by s.connection_id) "
        "select distinct s.metric_key, m.label, f.first, coalesce(c.display_name, c.external_account) as account from metric_snapshot s "
        "join read_from f on f.connection_id = s.connection_id join metric m on m.key = s.metric_key join platform_connection c on c.id = s.connection_id "
        "where s.observed_on >= $1 and s.observed_on < $2 and m.kind = 'delta' and m.unit in ('count', 'minor_currency', 'milli_count') order by 1, 4",
        start, end, connection_id)
    latest: dict[str, date] = {}
    for r in rows:
        latest[r["metric_key"]] = max(r["first"], latest.get(r["metric_key"], r["first"]))
    return [LateFigure(metric_key=key, label=next(r["label"] for r in rows if r["metric_key"] == key), first=first,
                       accounts=[r["account"] for r in rows if r["metric_key"] == key and r["first"] == first])
            for key, first in latest.items() if first > start and (began is None or first > began)]


@app.get("/api/kpis", response_model=KpiResponse)
async def kpis(
    days: int = Query(7),
    connection_id: uuid.UUID | None = Query(None),
    month: str | None = Query(None),
    principal: Principal = Depends(requires("read:kpis")),
):
    connection_id = None if connection_id is None else str(connection_id)
    if days not in ALLOWED_WINDOWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="days must be one of %s" % (ALLOWED_WINDOWS,),
        )
    async with app.state.db.tenant(principal.tenant_id) as conn:
        today = await conn.fetchval("select current_date")
        if month is None:
            rows = await fetch_kpis(conn, days=days, connection_id=connection_id)
            earlier = await fetch_kpis_before(conn, days=days, connection_id=connection_id)
        else:
            # a calendar month, so the dashboard can show the same days a monthly report holds
            start, end, before = month_range(month, today)
            access_rules.require(principal, access_rules.READ_REPORT, month=month)
            days = (end - start).days
            rows = await fetch_kpis_between(conn, start=start, end=end, connection_id=connection_id)
            earlier = await fetch_kpis_between(conn, start=before, end=start, connection_id=connection_id)
        history_from = await conn.fetchval("select min(observed_on) from metric_snapshot where $1::uuid is null or connection_id = $1::uuid", connection_id)
        # the latest of the stores' first days: before it at least one store is missing from the sum. A store that began after the month shown is in neither
        # month, and counting its day would hide one that began inside it.
        firsts = await conn.fetch(
            "select label, first from (select coalesce(c.display_name, c.external_account) as label, min(m.observed_on) as first from metric_snapshot m "
            "join platform_connection c on c.id = m.connection_id where c.platform = any($2::text[]) and ($1::uuid is null or c.id = $1::uuid) group by c.id) stores "
            "where $3::date is null or first < $3::date order by 1",
            connection_id, list(SALES_PLATFORMS), end if month is not None else None)
        store_from = max((r["first"] for r in firsts), default=None)
        store_from_names = [r["label"] for r in firsts if r["first"] == store_from] if len(firsts) > 1 else []
        # a day is read in full by a successful sync made after it; a store disconnected before both periods has nothing in either and is left out
        reads = await conn.fetch(
            "select label, until from (select coalesce(c.display_name, c.external_account) as label, max(least(r.finished_at::date, r.window_end + 1)) as until, "
            "c.status <> 'revoked' as connected from sync_run r "
            "join platform_connection c on c.id = r.connection_id "
            "where r.status in ('succeeded', 'partial') and c.platform = any($2::text[]) and ($1::uuid is null or c.id = $1::uuid) "
            "group by c.id having c.status <> 'revoked' or max(r.finished_at)::date > $3::date) stores "
            # a disconnected store counts only when it is all there is to show; beside a connected one it is named below
            "where connected or $1::uuid is not null or not exists (select 1 from platform_connection where platform = any($2::text[]) and status <> 'revoked') order by 1",
            connection_id, list(SALES_PLATFORMS), today - timedelta(days=2 * days))
        read_to = min((r["until"] for r in reads), default=None)
        read_to_names = [r["label"] for r in reads if r["until"] == read_to] if len(reads) > 1 else []
        late = [] if month is None else await _late_figures(conn, start, end, history_from, connection_id)
        # from the start of the period compared with: a store whose sales stop anywhere after that is not in both periods alike
        compared_from = before if month is not None else today - timedelta(days=2 * days)
        shown_to = min(end, today) if month is not None else today
        gone = await conn.fetch(
            "select coalesce(c.display_name, c.external_account) as label, max(least(r.finished_at::date, r.window_end + 1)) - 1 as last from sync_run r "
            "join platform_connection c on c.id = r.connection_id where r.status in ('succeeded', 'partial') and c.platform = any($1::text[]) and c.status = 'revoked' "
            "and $4::uuid is null and exists (select 1 from platform_connection where platform = any($1::text[]) and status <> 'revoked') "
            "and exists (select 1 from metric_snapshot m where m.connection_id = c.id and m.observed_on >= $2::date and m.value_numeric <> 0) group by c.id "
            "having max(least(r.finished_at::date, r.window_end + 1)) - 1 >= $2::date and max(least(r.finished_at::date, r.window_end + 1)) - 1 < $3::date - 1 order by 1",
            list(SALES_PLATFORMS), compared_from, shown_to, connection_id)
        # a store connected and never read has no day to name, so nothing above says the totals leave it out
        never = [] if connection_id or not rows else await conn.fetch(
            "select coalesce(c.display_name, c.external_account) as label from platform_connection c where c.platform = any($1::text[]) and c.status <> 'revoked' "
            "and not exists (select 1 from sync_run r where r.connection_id = c.id and r.status in ('succeeded', 'partial')) "
            "and not exists (select 1 from metric_snapshot m where m.connection_id = c.id) order by 1", list(SALES_PLATFORMS))
        # a key that sees reports from a later month is given nothing of the days before it, in the period or behind it
        floor = access_rules.first_day(principal)
        if floor is not None:
            rows = [r for r in rows if r["observed_on"] >= floor]
            earlier = [r for r in earlier if r["observed_on"] >= floor]
            gone = [r for r in gone if r["last"] >= floor]
            history_from = None if history_from is None else max(history_from, floor)
            if store_from is not None and store_from <= floor:
                store_from, store_from_names = floor, []
            late = [f for f in late if f.first > floor]
        if connection_id:
            last = await conn.fetchval("select max(synced_at) from metric_snapshot where connection_id = $1::uuid", connection_id)
        else:
            # the oldest of each connection's newest; a connection with nothing stored has no age to report, and nor has a disconnected one beside a connected one.
            # With every connection disconnected the saved figures are all that is shown, so they keep the time they were last read.
            last = await conn.fetchval(
                "select case when bool_or(c.status <> 'revoked') then min(s.latest) filter (where c.status <> 'revoked') else max(s.latest) end from platform_connection c cross join lateral (select max(synced_at) as latest from metric_snapshot m where m.connection_id = c.id) s"
            )
        known = await conn.fetch("select key, label, unit, kind from metric where key = any($1::text[])", sorted({r["metric_key"] for r in rows}))
    return KpiResponse(
        window_days=days,
        metrics=sorted({r["metric_key"] for r in rows}),
        catalog={r["key"]: MetricInfo(label=r["label"], unit=r["unit"], kind=r["kind"]) for r in known},
        points=[KpiPoint(**r) for r in rows],
        last_synced_at=last.isoformat() if last else None,
        today=today,
        earlier_points=[KpiPoint(**r) for r in earlier],
        history_from=history_from,
        store_from=store_from,
        store_from_names=store_from_names,
        read_to=read_to,
        read_to_names=read_to_names,
        late=late,
        disconnected=[DisconnectedStore(label=r["label"], last=r["last"]) for r in gone],
        unread_stores=[r["label"] for r in never],
    )


@app.get("/api/runs")
async def runs(connection_id: uuid.UUID | None = Query(None), principal: Principal = Depends(requires("read:runs"))):
    """The sync log. Exposed because "the number looks wrong" is unanswerable
    without it, and because a dashboard that hides its own staleness is worse than
    one that admits it."""
    async with app.state.db.tenant(principal.tenant_id) as conn:
        return {"runs": [
            {k: (v.isoformat() if hasattr(v, "isoformat") else
                 str(v) if k in ("id", "connection_id") else v)
             for k, v in r.items()}
            for r in await latest_runs(conn, connection_id=connection_id)
        ]}


@app.get("/api/connections")
async def connections(principal: Principal = Depends(requires("read:kpis"))):
    async with app.state.db.tenant(principal.tenant_id) as conn:
        rows = await conn.fetch(
            """
            select c.id, c.platform, c.external_account, c.display_name, c.status,
                   c.token_expires_at,
                   -- a disconnected account is not read at all, so it has no pause to lift; nor is a sample one
                   case when c.status = 'active' and c.external_account not ilike $1 and not s.enabled then s.paused_reason end as paused_reason
              from platform_connection c
              left join sync_schedule s on s.connection_id = c.id
             order by c.platform, c.external_account
            """,
            SAMPLE_ACCOUNT,
        )
    # credentials_enc is not in the SELECT, and that is deliberate rather than
    # incidental: the read path has no reason to load a credential, and a column
    # that is never fetched cannot be logged by accident.
    return {"connections": [
        {
            "id": str(r["id"]),
            "platform": r["platform"],
            "external_account": r["external_account"],
            "display_name": r["display_name"],
            "status": r["status"],
            "token_expires_at": (r["token_expires_at"].isoformat()
                                 if r["token_expires_at"] else None),
            "paused_reason": r["paused_reason"],
        }
        for r in rows
    ]}


@app.post("/api/connections/{connection_id}/resume")
async def resume_sync(connection_id: str, principal: Principal = Depends(requires("write:sync"))):
    """Switch a paused schedule back on and make the connection due now. The same permission as a sync by hand."""
    missing = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="connection not found")
    try:
        cid = str(uuid.UUID(connection_id))
    except ValueError:
        raise missing from None
    async with app.state.db.tenant(principal.tenant_id) as conn:
        found = await conn.fetchrow("select status from platform_connection where id = $1::uuid", cid)
        if found is None:
            raise missing
        if found["status"] != "active":
            raise _cannot_sync("This connection is not active, so there is nothing to resume.")
        await restart(conn, cid, principal.tenant_id)
    return {"id": cid, "resumed": True}


@app.post("/api/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_now(
    body: SyncRequest,
    background: BackgroundTasks,
    principal: Principal = Depends(requires("write:sync")),
):
    """Start the SAME job the scheduler runs, for one connection, in the background.

    202 rather than 200 because the work is not done when this returns. The
    important detail is the ownership check below: the connection id arrives from
    the client, so it is verified against the tenant-scoped session before
    anything is claimed. Without that, a valid token for tenant A could kick off
    a sync on tenant B's connection, which is a write reaching across the
    boundary even though no data comes back.

    A connection this server cannot sync answers 409 with the reason, so nothing
    is ever reported as queued when nothing was started.
    """
    try:
        asked_for = str(uuid.UUID(body.connection_id))
    except ValueError:  # not an id at all: no connection answers to it
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="connection not found") from None
    async with app.state.db.tenant(principal.tenant_id) as conn:
        found = await conn.fetchrow(
            "select id, platform, status from platform_connection where id = $1::uuid",
            asked_for,
        )
        running = found is not None and await conn.fetchval(
            "select exists (select 1 from sync_run where connection_id = $1::uuid and status = 'running' and lease_expires_at > now())",
            asked_for,
        )
        # by the database's clock, as the run's started_at is: the page tells this press's run from an earlier one by it
        queued_at = await conn.fetchval("select now()")
    if found is None:
        # 404, not 403. Confirming the row exists but belongs to someone else is a
        # tenant-enumeration oracle.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="connection not found"
        )
    if found["platform"] not in registry.platforms():
        raise _cannot_sync("This server has no connector for %s, so nothing was started." % found["platform"])
    if found["status"] != "active":
        raise _cannot_sync("This connection is not active, so nothing was started.")
    if running:
        raise _cannot_sync("A sync of this connection is already running.")

    connection_id = str(found["id"])
    connector = await _connector(principal.tenant_id, connection_id)
    # The end date is the first day NOT pulled, so today's orders are in the window.
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    asked = max(1, min(body.days, LONGEST_HAND_DAYS))
    # a platform serves only so far back: a day past that would come back empty and be written over the stored figures as no sales
    reach = registry.max_backfill_days(found["platform"])
    start = end - timedelta(days=min(asked, reach or asked))
    background.add_task(_run_manual_sync, principal.tenant_id, connection_id, connector, start, end)
    return {
        "accepted": True,
        "connection_id": connection_id,
        "queued_at": queued_at.isoformat(),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "limited_to_days": reach if reach and asked > reach else None,
        "note": "started in the background through the same claim path as the scheduler, "
                "so it cannot run concurrently with a scheduled sync",
    }


def _cannot_sync(reason: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=reason)


async def _connector(tenant_id: str, connection_id: str) -> Connector:
    """The connector for a stored connection, or 409 when its credential cannot be read. Only the worker role may select the credential."""
    try:
        return await stored_connector(app.state.worker_db, tenant_id, connection_id)
    except Unreadable as exc:
        raise _cannot_sync(str(exc)) from None


async def _run_manual_sync(tenant_id: str, connection_id: str, connector: Connector, start: date, end: date) -> None:
    """The run itself, after the answer has gone. The runner records the outcome in sync_run, which the sync log shows."""
    try:
        outcome = await SyncRunner(app.state.worker_db).run_once(
            tenant_id=tenant_id, connection_id=connection_id, connector=connector,
            window_start=start, window_end=end, trigger="manual",
        )
        log.info("manual sync finished", extra={"event": "manual_sync", "status": outcome.status, "claimed": outcome.claimed})
        if outcome.claimed and outcome.status in ("succeeded", "partial"):
            await recovered(app.state.worker_db, connection_id)
    except Exception:  # noqa: BLE001  there is no caller left to answer, and the run is already recorded as failed
        log.exception("manual sync failed", extra={"event": "manual_sync_failed"})
    finally:
        await keep_rotated(app.state.worker_db, tenant_id, connection_id, connector)
        await connector.aclose()
