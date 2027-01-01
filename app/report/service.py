"""Read the stored snapshots of one tenant's connections and produce the month's report.

The only database code in the report stage. It reads `metric_snapshot` and `sync_run` inside a
tenant-scoped transaction, so row level security filters both; nothing here calls a vendor API, the
same property the dashboard has. The arithmetic is in `monthly.py`, the narrative in `insights.py`,
the slides in `deck.py`.

A tenant has one store, and may have a website (Google Analytics 4), paid media accounts (Meta, Google Ads,
TikTok) and a search property (Search Console). Each of the extras is optional and is read from its own rows and
its own sync runs, so a source's days are never judged by another's. Several ad accounts are added together;
of several websites or search properties the oldest is reported and the deck says so. Every other connection
(payments, invoices, a CRM) is neither a store nor an extra and is not on the deck.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from app.db import Database
from app.report.deck import save_deck
from app.report.insights import Insights, ReportInsightWriter, write_insights
from app.report.monthly import MonthlyReport, ReportError, build_report, month_bounds, month_name, previous_month
from app.report.paid import attach_paid
from app.report.search import attach_search
from app.report.web import attach_web

#: The platforms whose orders and sales the report is about, then those for website traffic, paid media and search.
STORE_PLATFORMS = ("shopify", "lazada", "shopee", "tiktok_shop")
WEB_PLATFORMS = ("ga4",)
PAID_PLATFORMS = ("meta", "google_ads", "tiktok")
SEARCH_PLATFORMS = ("gsc",)
PLATFORM_NAMES = {"meta": "Meta", "google_ads": "Google Ads", "tiktok": "TikTok"}
#: Ad platforms count a purchase differently, so purchases are shown only when every account is Meta's.
PURCHASE_KEYS = ("ad_purchases", "ad_purchase_value")


@dataclass
class ReportInputs:
    label: str
    rows: list[dict]
    #: half-open (window_start, window_end) of every sync run that succeeded or was partial
    covered: list[tuple[date, date]]
    #: the website, paid media and search connections' rows and coverage, or None when the tenant has none
    web: "ReportInputs | None" = None
    paid: "ReportInputs | None" = None
    search: "ReportInputs | None" = None
    #: the per day top queries and pages of the search connection, for the month asked for
    top_rows: list[dict] | None = None
    #: the ad platforms behind `paid`
    platforms: tuple[str, ...] = ()
    #: what the deck has to say about what it left out
    notes: tuple[str, ...] = ()
    #: the ad accounts left out of the totals, one sentence each
    stopped: tuple[str, ...] = ()
    #: the days with stored figures that were dropped because they were not read in full
    unread: list[date] = field(default_factory=list)


async def _read(conn, connection_id, start: date, end: date, label: str, floor: date | None = None) -> ReportInputs:
    """One connection's stored rows and the sync windows that count as coverage.

    A day is read in full only by a sync that ended after it: one read during it holds part of it, so it is left out and drawn as missing. The same line the
    dashboard and the exports draw (web/lib/report/data.ts `readUntil`)."""
    until = await conn.fetchval("select max(least(finished_at::date, window_end + 1)) from sync_run where connection_id = $1 and status in ('succeeded', 'partial')",
                                connection_id)
    limit = end if until is None else min(end, until)
    # a key held to a later month is given nothing from before its first day
    start = max(start, floor or start)
    rows = await conn.fetch(
        "select observed_on, metric_key, value_numeric, currency from metric_snapshot "
        "where connection_id = $1 and observed_on >= $2 and observed_on < $3 "
        "order by observed_on, metric_key",
        connection_id, start, end,
    )
    runs = await conn.fetch(
        "select window_start, window_end from sync_run "
        "where connection_id = $1 and status in ('succeeded', 'partial') "
        "and window_end > $2 and window_start < $3 order by window_start",
        connection_id, start, end,
    )
    return ReportInputs(
        label=label,
        rows=[dict(r) for r in rows if r["observed_on"] < limit],
        covered=[(max(r["window_start"], start), min(r["window_end"], limit)) for r in runs if r["window_start"] < limit],
        unread=sorted({r["observed_on"] for r in rows if r["observed_on"] >= limit}),
    )


async def _first(conn, platforms: tuple[str, ...], connection_id: str | None, noun: str, month_start: date | None = None, month_end: date | None = None):
    """The named connection, or the oldest active one of these platforms (else a disconnected one with saved days in the month), and a note saying others are left out."""
    found = await conn.fetch(
        "select id, coalesce(display_name, external_account) as label from platform_connection c "
        "where (status = 'active' or ($3::date is not null and exists (select 1 from metric_snapshot m where m.connection_id = c.id and m.observed_on >= $3 and m.observed_on < $4))) "
        "and platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) "
        "order by (status = 'active') desc, created_at, id",
        connection_id, list(platforms), month_start, month_end,
    )
    if connection_id and not found:
        raise ReportError("no active %s connection found with that id" % noun)
    if not found:
        return None, None
    note = None
    if len(found) > 1:
        note = "The %s figures are those of %s only; %d other connected %s not in this report." % (
            noun, found[0]["label"], len(found) - 1, "one is" if len(found) == 2 else "ones are")
    return found[0], note


#: An account this many days of the report month behind the fullest one is an ordinary late sync; one further behind would take the others' days with it.
AD_LAG_DAYS = 3


def span_words(days: list[date]) -> str:
    """"31 October", or "26 to 31 October" for a run of days within one month."""
    first, last = days[0], days[-1]
    return "%d %s" % (last.day, last.strftime("%B")) if first == last else "%d to %d %s" % (first.day, last.day, last.strftime("%B"))


def _unread_notes(inputs: "ReportInputs", first: date) -> list[str]:
    """What the deck says about days of its month that hold figures and were left out."""
    notes = []
    for noun, part in ((None, inputs), ("website", inputs.web), ("ad", inputs.paid), ("search", inputs.search)):
        days = [d for d in part.unread if d >= first] if part is not None else []
        if not days:
            continue
        one = len(days) == 1
        if noun is None:
            notes.append("%s %s not read in full when this deck was made, so %s left out." % (span_words(days), "was" if one else "were", "it is" if one else "they are"))
        else:
            notes.append("The %s figures for %s were not read in full when this deck was made, so they are left out." % (noun, span_words(days)))
    return notes


def _days(count: int) -> str:
    return "1 day" if count == 1 else "%d days" % count


def _account_name(platform: str, label: str) -> str:
    """An ad account with no name of its own is stored under its bare number, which a client cannot read."""
    return "%s account %s" % (PLATFORM_NAMES[platform], label) if re.fullmatch(r"(act_|customers/)?[\d-]+", label) else label


def combine_ads(parts: list[tuple[str, ReportInputs]], start: date, end: date, left_out: list[str] | None = None) -> tuple[ReportInputs | None, str | None]:
    """Add several ad accounts' rows into one, over the days every account that is added can speak for.

    An account that has far fewer days of the report month than another (its token ran out, it was never synced) is left out and named, so it does not remove the
    others' spend. A day one of the added accounts was never asked about is left out for all of them, so it is drawn as missing and no total is short without
    saying so. Returns the combined inputs, or None and the reason, and in both cases what a reader must be told. `left_out` is given the sentences that name an
    account left out, for whoever has to reconnect it.
    """
    if not parts:
        return None, None
    days = [start + timedelta(days=i) for i in range((end - start).days)]
    first = (end - timedelta(days=1)).replace(day=1)
    month = {d for d in days if d >= first}
    before = {d for d in days if d < first}

    def speaks_for(p: ReportInputs) -> set[date]:
        with_rows = {r["observed_on"] for r in p.rows}
        return {d for d in days if d in with_rows or any(a <= d < b for a, b in p.covered)}

    spoken = [(platform, p, speaks_for(p)) for platform, p in parts]
    best = max(len(s & month) for _, _, s in spoken)
    kept = [x for x in spoken if x[2] and len(x[2] & month) >= best - AD_LAG_DAYS]
    notes = []
    for _, p, s in spoken:
        if any(p is q for _, q, _ in kept):
            continue
        if s & month:
            notes.append("Ad figures leave out %s, which has figures for only %s of %s (the last is %d %s)."
                         % (p.label, _days(len(s & month)), first.strftime("%B"), max(s & month).day, first.strftime("%B")))
        else:
            notes.append("Ad figures leave out %s, which has no figures for %s." % (p.label, first.strftime("%B")))
    if left_out is not None:
        left_out.extend(notes)
    if not kept:
        return None, " ".join(notes) or None
    if len({r["currency"].upper() for _, p, _ in kept for r in p.rows if r["currency"]}) > 1:
        return None, " ".join(["The ad accounts are billed in different currencies, so their figures are not added together."] + notes)
    # an account added lately knows only the end of the month before: comparing over the shared days alone would report the others' month as a few days of it
    most_before = max(len(s & before) for _, _, s in kept)
    short = [(p, s) for _, p, s in kept if len(s & before) < most_before - AD_LAG_DAYS or (most_before and not s & before)]
    if short:
        held = ["%s has figures for only %s of it" % (p.label, _days(len(s & before))) if s & before else "%s has no figures for it" % p.label for p, s in short]
        notes.append("Ad figures are not compared with %s: %s." % (max(before).strftime("%B"), ", ".join(held)))

    unread = sorted({d for _, p, _ in kept for d in p.unread})
    common = set.intersection(*(s for _, _, s in kept))
    if short:
        common -= before
    mixed = any(platform != "meta" for platform, _, _ in kept)
    totals: dict[tuple[date, str], dict] = {}
    for _, p, _ in kept:
        for row in p.rows:
            if row["observed_on"] not in common or (mixed and row["metric_key"] in PURCHASE_KEYS):
                continue
            key = (row["observed_on"], row["metric_key"])
            if key in totals:
                totals[key]["value_numeric"] += row["value_numeric"]
            else:
                totals[key] = dict(row)
    covered = [(d, d + timedelta(days=1)) for d in sorted(common)
               if all(any(a <= d < b for a, b in p.covered) for _, p, _ in kept)]
    if mixed:
        notes.insert(0, "Purchases are left out: the ad platforms count them differently.")
    combined = ReportInputs(label=", ".join(p.label for _, p, _ in kept), rows=[totals[k] for k in sorted(totals)],
                            covered=covered, platforms=tuple(sorted({platform for platform, _, _ in kept})), unread=unread)
    return combined, " ".join(notes) or None


async def month_stores(conn, first: date, end: date, connection_id: str | None = None) -> list:
    """The stores a report of the month [first, end) is about: the connected ones, oldest first, then any disconnected one with saved figures in the month, so a
    month is not sent short of a store without a word."""
    return await conn.fetch(
        "select id, coalesce(display_name, external_account) as label, status = 'active' as active from platform_connection c "
        "where platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) and (status = 'active' or (status = 'revoked' and exists "
        "(select 1 from metric_snapshot m where m.connection_id = c.id and m.observed_on >= $3 and m.observed_on < $4 and m.value_numeric <> 0))) "
        "order by (status = 'active') desc, created_at, id",
        connection_id, list(STORE_PLATFORMS), first, end,
    )


async def load_inputs(db: Database, tenant_id: str, year: int, month: int,
                      connection_id: str | None = None, web_connection_id: str | None = None,
                      paid_connection_id: str | None = None, search_connection_id: str | None = None, floor: date | None = None) -> ReportInputs:
    """The month and the month before it for the store and, when the tenant has them, the website, ads and search.

    `connection_id` names the store, `web_connection_id` the website, `paid_connection_id` the ad account and
    `search_connection_id` the search property. Two stores would be added into one doubled total, so with more
    than one and no name the report is refused. `floor` is the first day the asker may see figures of.
    """
    start = date(*previous_month(year, month), 1)
    first, end = month_bounds(year, month)
    async with db.tenant(tenant_id) as conn:
        found = await month_stores(conn, first, end, connection_id)
        # the connected store is the report's own; a disconnected one is it when it is named, or when it is all there is
        stores = [s for s in found if s["active"]] or found
        if not stores:
            raise ReportError("no active connection found for this tenant")
        if len(stores) > 1:
            # Two connections would be summed into one doubled total.
            raise ReportError("this tenant has %d active connections, name one with --connection" % len(stores))
        # With several stores, an ad account, a website or a search property cannot be told apart by store: only one named for this report goes in.
        active_stores = await conn.fetchval("select count(*) from platform_connection where status = 'active' and platform = any($1::text[])", list(STORE_PLATFORMS))
        shared = active_stores > (1 if stores[0]["active"] else 0)
        gone_note = None
        if connection_id is None:
            gone = [s["label"] for s in found if s["id"] != stores[0]["id"]]
            if gone:
                gone_note = "%s %s disconnected, so %s sales for the month are not in this deck." % (" and ".join(gone), "is" if len(gone) == 1 else "are", "its" if len(gone) == 1 else "their")
        left = []
        if shared:
            for noun, platforms, named in (("ad", PAID_PLATFORMS, paid_connection_id), ("website", WEB_PLATFORMS, web_connection_id), ("search", SEARCH_PLATFORMS, search_connection_id)):
                if not named and await conn.fetchval("select exists (select 1 from platform_connection where status = 'active' and platform = any($1::text[]))", list(platforms)):
                    left.append(noun)
        stores_note = None
        if left:
            what = " and ".join([", ".join(left[:-1]), left[-1]] if len(left) > 1 else left)
            stores_note = "%s figures are left out: this account has %d stores, and these figures cannot be told apart by store." % (what.capitalize(), active_stores + (0 if stores[0]["active"] else 1))
        site, site_note = (None, None) if shared and not web_connection_id else await _first(conn, WEB_PLATFORMS, web_connection_id, "website", first, end)
        search, search_note = (None, None) if shared and not search_connection_id else await _first(conn, SEARCH_PLATFORMS, search_connection_id, "search", first, end)
        ads = await conn.fetch(
            "select id, platform, coalesce(display_name, external_account) as label from platform_connection c "
            "where (status = 'active' or exists (select 1 from metric_snapshot m where m.connection_id = c.id and m.observed_on >= $3 and m.observed_on < $4)) "
            "and platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) "
            "order by created_at, id",
            paid_connection_id, list(PAID_PLATFORMS), first, end,
        )
        if shared and not paid_connection_id:
            ads = []
        if paid_connection_id and not ads:
            raise ReportError("no active paid media connection found with that id")
        inputs = await _read(conn, stores[0]["id"], start, end, stores[0]["label"], floor)
        if site:
            inputs.web = await _read(conn, site["id"], start, end, site["label"], floor)
        ad_note = None
        stopped: list[str] = []
        if len(ads) == 1:
            inputs.paid = await _read(conn, ads[0]["id"], start, end, _account_name(ads[0]["platform"], ads[0]["label"]), floor)
            inputs.paid.platforms = (ads[0]["platform"],)
        elif ads:
            parts = [(a["platform"], await _read(conn, a["id"], start, end, _account_name(a["platform"], a["label"]), floor)) for a in ads]
            inputs.paid, ad_note = combine_ads(parts, start, end, stopped)
        inputs.stopped = tuple(stopped)
        inputs.notes = tuple(n for n in (gone_note, stores_note, site_note, ad_note, search_note) if n)
        if search:
            inputs.search = await _read(conn, search["id"], start, end, search["label"], floor)
            top = await conn.fetch(
                "select observed_on, dimension, key, clicks, impressions, position_milli from search_top_row "
                "where connection_id = $1 and observed_on >= $2 and observed_on < $3 order by observed_on, dimension, key",
                search["id"], first, end,
            )
            left_out_days = set(inputs.search.unread)
            inputs.top_rows = [dict(r) for r in top if r["observed_on"] not in left_out_days]
    inputs.notes = (*_unread_notes(inputs, first), *inputs.notes)
    return inputs


async def generate(
    db: Database,
    tenant_id: str,
    year: int,
    month: int,
    out: str | Path,
    *,
    connection_id: str | None = None,
    web_connection_id: str | None = None,
    paid_connection_id: str | None = None,
    search_connection_id: str | None = None,
    writer: ReportInsightWriter | None = None,
    data_note: str = "",
    as_of: date | None = None,
    floor: date | None = None,
) -> tuple[Path, MonthlyReport, Insights]:
    """Load, compute, write the narrative, save the deck. Raises ReportError when it cannot."""
    # A source's name is passed only when one was given, so a caller that wraps load_inputs for the store alone is unaffected.
    named = {key: value for key, value in (("web_connection_id", web_connection_id), ("paid_connection_id", paid_connection_id),
                                           ("search_connection_id", search_connection_id), ("floor", floor)) if value}
    withheld = floor is not None and floor > date(*previous_month(year, month), 1)
    inputs = await load_inputs(db, tenant_id, year, month, connection_id, **named)
    report = build_report(inputs.rows, year, month, label=inputs.label, covered=inputs.covered, as_of=as_of)
    if inputs.web is not None:
        attach_web(report, inputs.web.rows, label=inputs.web.label, covered=inputs.web.covered, as_of=as_of)
    if inputs.paid is not None:
        attach_paid(report, inputs.paid.rows, label=inputs.paid.label, covered=inputs.paid.covered, as_of=as_of,
                    platforms=tuple(PLATFORM_NAMES[p] for p in inputs.paid.platforms))
    if inputs.search is not None:
        attach_search(report, inputs.search.rows, inputs.top_rows or [], label=inputs.search.label,
                      covered=inputs.search.covered, as_of=as_of)
    if withheld:
        report.withheld = True
        data_note = " ".join(n for n in (data_note, "This key sees reports from %s on, so this deck holds nothing of the month before." % month_name(year, month)) if n)
    insights = await write_insights(report, writer)
    try:
        saved = save_deck(report, insights, out, data_note=" ".join(n for n in (data_note, *inputs.notes) if n))
    except OSError as exc:
        # Not a database fault: most often the previous deck is still open in PowerPoint.
        raise ReportError("the deck could not be saved to %s (%s); close it if it is open" % (out, type(exc).__name__)) from exc
    return saved, report, insights
