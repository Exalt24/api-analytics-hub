"""Mail last month's report to each account whose day has come. Run once a day (deploy/hub-monthly-reports.timer, or a cron line).

    python scripts/send_monthly_reports.py

Needs DATABASE_URL and the SMTP settings of app/report/schedule.py. Exit 0: everything due was sent or had been already. Exit 1: at least one send failed (it is tried
again on the next run) or may have gone out without the mail server saying so (it is not). Exit 2: it could not start.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Database  # noqa: E402
from app.report.schedule import MailNotSet, send_due, smtp_sender  # noqa: E402


async def run() -> int:
    try:
        send = smtp_sender()
        db = Database(max_size=4)
        worker = Database(role="sync_worker", min_size=1, max_size=1)
    except (MailNotSet, RuntimeError, ValueError) as exc:
        print("nothing sent: %s" % exc, file=sys.stderr)
        return 2
    try:
        await db.connect()
        await worker.connect()
        outcomes = await send_due(db, worker, send, today=datetime.now(timezone.utc).date())
    except Exception as exc:  # noqa: BLE001 - a database error can carry the host and user, so only its class is printed
        print("nothing sent: %s" % type(exc).__name__, file=sys.stderr)
        return 2
    finally:
        await worker.close()
        await db.close()
    for o in outcomes:
        print("%s %s %s %s" % (o.tenant_id, o.month, o.state, o.detail))
    print("%d due" % len(outcomes))
    return 1 if any(o.state in ("failed", "unsure") for o in outcomes) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
