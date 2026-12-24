"""Command line. See README.md.

    python -m norway_leads collect  [--refresh] [--existing records.csv]   download the bulk file and rebuild both lists
    python -m norway_leads update   [--existing records.csv]               apply the change feed (the scheduled job)
    python -m norway_leads websites [--limit 200]                          look for websites on a sample
    python -m norway_leads report                                          write run_summary.json and the CSV files
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from norway_leads import pipeline, report, source
from norway_leads.alerts import alert
from norway_leads.store import Store
from norway_leads.websites import Checker

DATA = Path(__file__).resolve().parent / "data"
BULK_NAME = "enheter_alle.json.gz"


def _setup_log(directory: Path) -> None:
    log = logging.getLogger("norway_leads")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    handlers: list[logging.Handler] = [logging.FileHandler(directory / "collector.log", encoding="utf-8")]
    if sys.stderr is not None:          # pythonw has no console
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="norway_leads", description="Business lead lists from the Norwegian business register.")
    top.add_argument("--data-dir", type=Path, default=DATA, help="database, downloads, exports and log (default: norway_leads/data)")
    top.add_argument("--webhook", default=os.environ.get("NORWAY_LEADS_WEBHOOK", ""), help="where a source failure is posted")
    jobs = top.add_subparsers(dest="job", required=True)
    collect = jobs.add_parser("collect", help="load the whole register")
    collect.add_argument("--refresh", action="store_true", help="download again even when the file is there")
    collect.add_argument("--file", type=Path, help="read this gzip JSON file instead of downloading")
    collect.add_argument("--force", action="store_true", help="accept a file that gives under half as many records as before")
    update = jobs.add_parser("update", help="apply the change feed")
    for job in (collect, update):
        job.add_argument("--existing", type=Path, help="CSV of records you already have (org_number, phone, name)")
    websites = jobs.add_parser("websites", help="look for websites on a sample")
    websites.add_argument("--limit", type=int, default=200)
    websites.add_argument("--seed", type=int, default=1)
    websites.add_argument("--delay", type=float, default=1.0, help="seconds between requests (at least 0.5)")
    websites.add_argument("--max-seconds", type=float, help="stop after this long; run again to go on")
    jobs.add_parser("report", help="write run_summary.json and the CSV files")
    return top


def _collect(args: argparse.Namespace, store: Store) -> None:
    bulk = args.file or args.data_dir / BULK_NAME
    marker = pipeline.produced_marker(bulk)
    if not args.file and (args.refresh or not bulk.exists()):
        started = time.monotonic()
        with source.client() as http:
            produced = source.download_bulk(http, bulk)
        marker.write_text(produced, encoding="utf-8")
        pipeline.note_download(store, time.monotonic() - started, bulk.stat().st_size)
    produced = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    stats = pipeline.collect(store, source.iter_bulk(bulk), produced=produced, force=args.force)
    logging.getLogger("norway_leads").info("collect: %s", json.dumps(stats))


def _write_outputs(args: argparse.Namespace, store: Store) -> None:
    written = report.export(store, args.data_dir)
    summary = report.build_report(store)
    summary["run_seconds"] = store.get("seconds", {})
    summary["bulk_file_bytes"] = store.get("bulk_file_bytes")
    target = args.data_dir / "run_summary.json"
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    short = {key: value for key, value in summary.items() if key not in ("by_industry", "by_municipality")}
    print(json.dumps(short, ensure_ascii=True, indent=2))
    print(f"written: {', '.join(f'{name} ({rows} rows)' for name, rows in written.items())} and {target.name} in {args.data_dir}")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    _setup_log(args.data_dir)
    log = logging.getLogger("norway_leads")
    store = Store(args.data_dir / "leads.sqlite")
    try:
        if getattr(args, "existing", None):
            log.info("loaded %d existing records", store.load_existing(args.existing))
        if args.job == "collect":
            _collect(args, store)
            _write_outputs(args, store)
        elif args.job == "update":
            with source.client() as http:
                log.info("update: %s", pipeline.update(store, http))
            _write_outputs(args, store)
        elif args.job == "websites":
            with source.client() as http:
                checker = Checker(http, delay=max(args.delay, 0.5))
                print(json.dumps(pipeline.check_websites(store, checker, limit=args.limit, seed=args.seed, max_seconds=args.max_seconds)))
        else:
            _write_outputs(args, store)
    except source.SourceError as error:
        alert(f"{args.job} failed: {error}", args.webhook)
        return 1
    except Exception as error:
        log.exception("%s failed", args.job)
        alert(f"{args.job} failed: {type(error).__name__}", args.webhook)
        return 1
    finally:
        store.close()
        for handler in log.handlers:
            handler.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
