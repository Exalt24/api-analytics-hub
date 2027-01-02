# LIFESPAN: permanent
"""Build the monthly report deck for one tenant's connection from the stored snapshots.

    DATABASE_URL=postgresql://... python scripts/monthly_report.py --month 2026-10 --tenant <tenant uuid> [--connection <uuid>] [--web-connection <uuid>] [--paid-connection <uuid>] [--search-connection <uuid>] [--out report.pptx] [--dump] [--drive-folder <folder id>]

Reads stored snapshots only, never a vendor API. A tenant with an active Google Analytics 4 connection
gets the website figures in the same deck, one with a Meta ad account gets a paid media slide and one with a
Search Console property gets a search slide (seven slides for a store alone, ten with all three); a tenant
with none of them gets the store-only deck exactly as before. The narrative is written by a model only
when GROQ_API_KEY or LLM_API_KEY is set (and --no-model is not); otherwise, or when the
model's text names a number that is not among the computed figures, a fixed template writes
it. The command prints which writer ran and why a refused text was refused; no slide says so. The key is never printed.

With --drive-folder (or GOOGLE_DRIVE_FOLDER_ID) the finished deck is then delivered to that Google Drive folder, the same step the
n8n run does for Slack and email (app/report/drive.py, docs/drive-delivery.md): the file name is stable for a tenant and month, so a rerun
replaces the file and never adds a second one. A Drive failure is reported and exits 3, after the deck itself was written.

Exit 0: the deck was written (and delivered, when asked). Exit 2: the report could not be produced, with the reason. Exit 3: the deck was
written but the Drive delivery failed.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncpg  # noqa: E402

from app.db import Database, UnsafeDatabaseRole  # noqa: E402
from app.report import drive  # noqa: E402
from app.report.deck import dump_deck  # noqa: E402
from app.report.insights import ReportInsightWriter  # noqa: E402
from app.report.monthly import ReportError  # noqa: E402
from app.report.service import generate  # noqa: E402

MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def parse_month(text: str) -> tuple[int, int]:
    m = MONTH_RE.match(text)
    if not m:
        raise argparse.ArgumentTypeError("use YYYY-MM, for example 2026-10")
    return int(m.group(1)), int(m.group(2))


def model_writer(disabled: bool) -> ReportInsightWriter | None:
    key = os.environ.get("GROQ_API_KEY") or os.environ.get("LLM_API_KEY")
    return ReportInsightWriter(key) if key and not disabled else None


async def run(args: argparse.Namespace) -> int:
    year, month = args.month
    out = args.out or "monthly_report_%04d-%02d%s.pptx" % (year, month, "_" + args.connection[:8] if args.connection else "")
    try:
        db = Database(max_size=2)
    except RuntimeError as exc:  # DATABASE_URL is not set
        print("no report: %s" % exc, file=sys.stderr)
        return 2
    try:
        await db.connect()
        path, report, insights = await generate(
            db, args.tenant, year, month, out,
            connection_id=args.connection, web_connection_id=args.web_connection,
            paid_connection_id=args.paid_connection, search_connection_id=args.search_connection,
            writer=model_writer(args.no_model), data_note=args.data_note, as_of=args.as_of,
        )
    except ReportError as exc:
        print("no report: %s" % exc, file=sys.stderr)
        return 2
    except (OSError, asyncpg.PostgresError, UnsafeDatabaseRole) as exc:
        # The class only: a connection error can carry the host and user, never print it whole.
        print("no report: the database could not be read (%s)" % type(exc).__name__, file=sys.stderr)
        return 2
    finally:
        await db.close()
    extras = [name for name, part in (("website", report.web), ("ad", report.paid), ("search", report.search)) if part is not None]
    print("wrote %s (%s%s, insights: %s)" % (
        path, report.current.name, (" with " + ", ".join(extras) + " figures") if extras else "", insights.source))
    if insights.rejected_reason:
        print("model text not used: %s" % insights.rejected_reason)
    if args.dump:
        print(dump_deck(path))
    if args.drive_folder or os.environ.get("GOOGLE_DRIVE_FOLDER_ID"):
        return deliver_to_drive(path, args)
    return 0


def deliver_to_drive(path: str, args: argparse.Namespace) -> int:
    """The Drive delivery step: upload the finished deck under its stable name. Returns the exit code."""
    year, month = args.month
    # one client with two stores has two decks: naming both by the client alone let the second replace the first
    name = args.drive_name or drive.deck_name("%04d-%02d" % (year, month), "-".join(part[:8] for part in (args.tenant, args.connection) if part))
    try:
        env = {**os.environ, "GOOGLE_DRIVE_FOLDER_ID": args.drive_folder or os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "")}
        client, folder = drive.from_env(env)
        with open(path, "rb") as fh:
            done = client.deliver(fh.read(), name, folder)
    except (drive.DriveError, OSError) as exc:
        print("deck written, but not delivered to Drive: %s" % exc, file=sys.stderr)
        return 3
    print("Drive: %s %s (id %s, %d bytes%s)" % (done.action, done.name, done.file_id, done.size,
                                                  ", %d other file(s) with that name left alone" % done.duplicates if done.duplicates else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--month", type=parse_month, required=True, help="YYYY-MM")
    p.add_argument("--tenant", required=True, help="tenant uuid")
    p.add_argument("--connection", help="store connection uuid, needed when the tenant has more than one store")
    p.add_argument("--web-connection", help="website (GA4) connection uuid; with more than one and none named, the oldest is used and the report says so")
    p.add_argument("--paid-connection", help="ad account connection uuid; with none named, every ad account is added together")
    p.add_argument("--search-connection", help="search property (Search Console) connection uuid; with more than one and none named, the oldest is used and the report says so")
    p.add_argument("--out", help="deck path, default monthly_report_<month>.pptx")
    p.add_argument("--drive-folder", help="Google Drive folder id to deliver the finished deck to (default: GOOGLE_DRIVE_FOLDER_ID)")
    p.add_argument("--drive-name", help="the file name in Drive (default: monthly-report-<tenant prefix>[-<store prefix>]-<month>.pptx, stable so a rerun replaces it)")
    p.add_argument("--no-model", action="store_true", help="use the template even when a key is set")
    p.add_argument("--dump", action="store_true", help="print the saved deck back as text")
    p.add_argument("--data-note", default="", help="a line printed on the title slide")
    p.add_argument("--as-of", type=date.fromisoformat, default=None, help="treat this date as today (YYYY-MM-DD)")
    return asyncio.run(run(p.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
