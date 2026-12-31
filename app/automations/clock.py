"""The timed work of the flows, run on the same clock as the syncs (app/sync/clock.py): one path for the loop, the webhooks and the tick route.

Each step is apart: one that fails is logged and the others still run. A database that has not had a step's migration yet is passed over.
"""
from __future__ import annotations

import logging

import asyncpg

from app.automations import ads, comments, disputes, receipts, shipping, tools
from app.conversions import resend
from app.sync.clock import run_due

log = logging.getLogger("hub")

#: tool -> (minutes between two turns, the work for one tenant)
TOOL_TURNS = {
    "dropbox": (5, receipts.process_inbox),
    "meta_page": (10, comments.sweep),
    "meta_ads": (24 * 60, ads.daily_plan),
}


async def tool_turns(app_db, worker_db) -> None:
    for tool, (minutes, work) in TOOL_TURNS.items():
        # the turn is taken in the same statement that finds it, so two clocks never do one tenant's work twice
        async with worker_db.unscoped() as conn:
            due = await conn.fetch("update tool_connection set next_run_at = now() + make_interval(mins => $2) where tool = $1 and next_run_at <= now() returning tenant_id",
                                   tool, minutes)
        for row in due:
            try:
                await work(app_db, worker_db, str(row["tenant_id"]))
            except tools.NotConnected:
                continue
            except Exception:  # noqa: BLE001  each flow writes its own problem on the connection
                log.exception("a timed flow failed", extra={"event": "flow_failed", "platform": tool})


async def run_all(worker_db, app_db, connector_for):
    """Sync what is due, then give the flows their turn. Returns the sync outcomes, as `run_due` does."""
    outcomes = await run_due(worker_db, connector_for)
    steps = (
        ("shipments", lambda: shipping.retry_pending(app_db, worker_db)),
        ("tracking", lambda: shipping.ask_again(app_db, worker_db)),
        ("conversions", lambda: resend.run(worker_db)),
        ("tools", lambda: tool_turns(app_db, worker_db)),
        ("filing", lambda: receipts.file_due(app_db, worker_db)),
        ("disputes", lambda: disputes.refresh_due(app_db, worker_db, connector_for)),
    )
    for name, step in steps:
        try:
            await step()
        except asyncpg.UndefinedTableError:
            continue
        except Exception:  # noqa: BLE001  one step never takes the others or the syncs with it
            log.exception("a clock step failed", extra={"event": "clock_step_failed", "step": name})
    return outcomes
