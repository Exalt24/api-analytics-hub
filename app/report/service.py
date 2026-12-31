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

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from app.db import Database
from app.report.deck import save_deck
from app.report.insights import Insights, ReportInsightWriter, write_insights
from app.report.monthly import MonthlyReport, ReportError, build_report, month_bounds, previous_month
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


async def _read(conn, connection_id, start: date, end: date, label: str) -> ReportInputs:
    """One connection's stored rows and the sync windows that count as coverage."""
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
        rows=[dict(r) for r in rows],
        covered=[(r["window_start"], r["window_end"]) for r in runs],
    )


async def _first(conn, platforms: tuple[str, ...], connection_id: str | None, noun: str):
    """The named connection, or the oldest active one of these platforms, and a note saying others are left out."""
    found = await conn.fetch(
        "select id, coalesce(display_name, external_account) as label from platform_connection "
        "where status = 'active' and platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) "
        "order by created_at, id",
        connection_id, list(platforms),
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


def combine_ads(parts: list[tuple[str, ReportInputs]], start: date, end: date) -> tuple[ReportInputs | None, str | None]:
    """Add several ad accounts' rows into one, over the days every account can speak for.

    A day one account was never asked about is left out for all of them, so it is drawn as missing and no total
    is short without saying so. An account with nothing stored for either month is left out of the reckoning.
    Returns the combined inputs, or None and the reason when their currencies differ.
    """
    parts = [(platform, p) for platform, p in parts if p.rows or p.covered]
    if not parts:
        return None, None
    if len({r["currency"].upper() for _, p in parts for r in p.rows if r["currency"]}) > 1:
        return None, "The ad accounts are billed in different currencies, so their figures are not added together."
    days = [start + timedelta(days=i) for i in range((end - start).days)]

    def speaks_for(p: ReportInputs) -> set[date]:
        with_rows = {r["observed_on"] for r in p.rows}
        return {d for d in days if d in with_rows or any(a <= d < b for a, b in p.covered)}

    common = set.intersection(*(speaks_for(p) for _, p in parts))
    mixed = any(platform != "meta" for platform, _ in parts)
    totals: dict[tuple[date, str], dict] = {}
    for _, p in parts:
        for row in p.rows:
            if row["observed_on"] not in common or (mixed and row["metric_key"] in PURCHASE_KEYS):
                continue
            key = (row["observed_on"], row["metric_key"])
            if key in totals:
                totals[key]["value_numeric"] += row["value_numeric"]
            else:
                totals[key] = dict(row)
    covered = [(d, d + timedelta(days=1)) for d in sorted(common)
               if all(any(a <= d < b for a, b in p.covered) for _, p in parts)]
    note = "Purchases are left out: the ad platforms count them differently." if mixed else None
    combined = ReportInputs(label=", ".join(p.label for _, p in parts), rows=[totals[k] for k in sorted(totals)],
                            covered=covered, platforms=tuple(sorted({platform for platform, _ in parts})))
    return combined, note


async def load_inputs(db: Database, tenant_id: str, year: int, month: int,
                      connection_id: str | None = None, web_connection_id: str | None = None,
                      paid_connection_id: str | None = None, search_connection_id: str | None = None) -> ReportInputs:
    """The month and the month before it for the store and, when the tenant has them, the website, ads and search.

    `connection_id` names the store, `web_connection_id` the website, `paid_connection_id` the ad account and
    `search_connection_id` the search property. Two stores would be added into one doubled total, so with more
    than one and no name the report is refused.
    """
    start = date(*previous_month(year, month), 1)
    first, end = month_bounds(year, month)
    async with db.tenant(tenant_id) as conn:
        stores = await conn.fetch(
            "select id, coalesce(display_name, external_account) as label from platform_connection "
            "where status = 'active' and platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) "
            "order by created_at",
            connection_id, list(STORE_PLATFORMS),
        )
        if not stores:
            raise ReportError("no active connection found for this tenant")
        if len(stores) > 1:
            # Two connections would be summed into one doubled total.
            raise ReportError("this tenant has %d active connections, name one with --connection" % len(stores))
        site, site_note = await _first(conn, WEB_PLATFORMS, web_connection_id, "website")
        search, search_note = await _first(conn, SEARCH_PLATFORMS, search_connection_id, "search")
        ads = await conn.fetch(
            "select id, platform, coalesce(display_name, external_account) as label from platform_connection "
            "where status = 'active' and platform = any($2::text[]) and ($1::uuid is null or id = $1::uuid) "
            "order by created_at, id",
            paid_connection_id, list(PAID_PLATFORMS),
        )
        if paid_connection_id and not ads:
            raise ReportError("no active paid media connection found with that id")
        inputs = await _read(conn, stores[0]["id"], start, end, stores[0]["label"])
        if site:
            inputs.web = await _read(conn, site["id"], start, end, site["label"])
        ad_note = None
        if len(ads) == 1:
            inputs.paid = await _read(conn, ads[0]["id"], start, end, ads[0]["label"])
            inputs.paid.platforms = (ads[0]["platform"],)
        elif ads:
            parts = [(a["platform"], await _read(conn, a["id"], start, end, a["label"])) for a in ads]
            inputs.paid, ad_note = combine_ads(parts, start, end)
        inputs.notes = tuple(n for n in (site_note, ad_note, search_note) if n)
        if search:
            inputs.search = await _read(conn, search["id"], start, end, search["label"])
            top = await conn.fetch(
                "select observed_on, dimension, key, clicks, impressions, position_milli from search_top_row "
                "where connection_id = $1 and observed_on >= $2 and observed_on < $3 order by observed_on, dimension, key",
                search["id"], first, end,
            )
            inputs.top_rows = [dict(r) for r in top]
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
) -> tuple[Path, MonthlyReport, Insights]:
    """Load, compute, write the narrative, save the deck. Raises ReportError when it cannot."""
    # A source's name is passed only when one was given, so a caller that wraps load_inputs for the store alone is unaffected.
    named = {key: value for key, value in (("web_connection_id", web_connection_id), ("paid_connection_id", paid_connection_id),
                                           ("search_connection_id", search_connection_id)) if value}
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
    insights = await write_insights(report, writer)
    try:
        saved = save_deck(report, insights, out, data_note=" ".join(n for n in (data_note, *inputs.notes) if n))
    except OSError as exc:
        # Not a database fault: most often the previous deck is still open in PowerPoint.
        raise ReportError("the deck could not be saved to %s (%s); close it if it is open" % (out, type(exc).__name__)) from exc
    return saved, report, insights
