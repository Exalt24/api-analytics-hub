"""The clock's turn for sale reports Meta did not take, or that a restart cut off: sent again each hour for the seven days Meta accepts an event.
The event id `purchase.<order id>` is the same every time, so Meta counts the sale once however often it arrives.
"""
from __future__ import annotations

import json
import logging

from app.conversions import meta

log = logging.getLogger("hub")

#: Said beside a report that failed, while its event is held to be sent again, and what takes its place once it is let go.
HELD = "It is sent again each hour for seven days."
LET_GO = "It was tried for seven days and is not sent again."


async def run(worker_db, limit: int = 20) -> int:
    async with worker_db.unscoped() as conn:
        await conn.execute("update shopify_delivery set conversion_event = null, conversion_note = replace(conversion_note, $1, $2) "
                           "where conversion_event is not null and received_at < now() - interval '7 days'", HELD, LET_GO)
        # the turn is taken in the same statement that finds it, so two clocks do not send one report twice at once
        rows = await conn.fetch(
            "update shopify_delivery set conversion_tried_at = now() where conversion_event is not null and webhook_id in "
            "(select webhook_id from shopify_delivery where conversion_event is not null and conversion_tried_at < now() - interval '1 hour' "
            "order by conversion_tried_at limit $1) and conversion_tried_at < now() - interval '1 hour' returning webhook_id, conversion_event", limit)
    reports = {r["webhook_id"]: r["conversion_event"] for r in rows}
    for webhook_id, event in reports.items():
        try:
            result, note = "sent", await meta.send_event(json.loads(event))
        except meta.ConversionSkipped as exc:
            result, note = "skipped", str(exc)
        except meta.ConversionFailed as exc:
            result, note = "failed", str(exc)
            log.warning("conversion not sent", extra={"event": "conversion_failed"})
        await keep(worker_db, webhook_id, result, note)
    return len(reports)


async def hold(worker_db, webhook_id: str, order: dict, fbc: str | None) -> None:
    """Keep the report as it will be sent, on every row of its delivery. Nothing is kept when this hub would not send it."""
    try:
        meta.ready()
        event = meta.purchase_event(order, fbc)
    except meta.ConversionSkipped:
        return
    async with worker_db.unscoped() as conn:
        await conn.execute("update shopify_delivery set conversion_event = $2::jsonb, conversion_tried_at = now() where webhook_id = $1", webhook_id, json.dumps(event))


async def keep(worker_db, webhook_id: str, result: str, note: str) -> None:
    """What became of a report, on every row of its delivery. The event is held only while there is something left to send."""
    if result == "failed":
        note = "%s. %s" % (note.rstrip("."), HELD)
    async with worker_db.unscoped() as conn:
        await conn.execute(
            "update shopify_delivery set conversion = $2, conversion_note = $3, conversion_event = case when $2 = 'failed' then conversion_event end "
            "where webhook_id = $1", webhook_id, result, note)
