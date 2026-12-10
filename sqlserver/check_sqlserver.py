#!/usr/bin/env python
# LIFESPAN: permanent (loads the Power BI sample CSVs into SQL Server, refreshes the report table, and compares every report figure with the one worked out from the CSV files)
"""Run the SQL Server copy of the Power BI model and check it.

    python sqlserver/check_sqlserver.py            start SQL Server in Docker if needed, load, refresh, compare with the CSV figures
    python sqlserver/check_sqlserver.py --break    change one day's net sales in the database, refresh, and require the comparison to FAIL, then put it back
    python sqlserver/check_sqlserver.py --dirty    stage a file with bad rows, load it, and require every bad row to land in the quarantine table
    python sqlserver/check_sqlserver.py --checks   print the data checks list (dq.vw_checks)
    python sqlserver/check_sqlserver.py --stop     remove the container

The figures are the ones `powerbi/check_model.py` compares with the Power BI model: they come from `expected_figures()` (plain Python over the CSV files) and the
comparison is that script's `compare()`, so the SQL views and the DAX measures are held to the same list of numbers. SQL Server 2022 Linux image, sqlcmd inside the
container, no driver to install. The container listens on 127.0.0.1 only and its password is a throwaway for this lab.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "powerbi"))
from check_model import compare, expected_figures

IMAGE = "mcr.microsoft.com/mssql/server:2022-latest"
NAME = "analytics-hub-mssql"
PASSWORD = os.environ.get("AHUB_MSSQL_PASSWORD", "Ahub!Lab2026x")
PORT = os.environ.get("AHUB_MSSQL_PORT", "14331")
SQLCMD = "/opt/mssql-tools18/bin/sqlcmd"
DATA = HERE.parent / "powerbi" / "data"
REMOTE = "/tmp/ahub"
CSV_TABLES = {"dim_metric.csv": "stg.metric", "dim_connection.csv": "stg.connection", "fact_snapshot.csv": "stg.snapshot", "sync_run.csv": "stg.sync_run"}


def docker(*args: str, timeout: int = 600, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)
    if check and done.returncode:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def sqlcmd(*args: str, timeout: int = 300, check: bool = True) -> str:
    return docker("exec", NAME, SQLCMD, "-C", "-S", "localhost", "-U", "sa", "-P", PASSWORD, "-b", *args, timeout=timeout, check=check)


def query(sql: str) -> list[list[str]]:
    """Rows of one result set, each split on `|`, no header."""
    out = sqlcmd("-d", "AnalyticsHub", "-s", "|", "-W", "-h", "-1", "-Q", "SET NOCOUNT ON; " + sql)
    return [line.split("|") for line in out.splitlines() if line.strip()]


def ensure_server() -> None:
    running = docker("ps", "--filter", f"name=^{NAME}$", "--format", "{{.Names}}", check=False).strip()
    if not running:
        docker("rm", "-f", NAME, check=False)
        docker("run", "-d", "--name", NAME, "-e", "ACCEPT_EULA=Y", "-e", f"MSSQL_SA_PASSWORD={PASSWORD}", "-e", "MSSQL_PID=Developer",
               "-p", f"127.0.0.1:{PORT}:1433", IMAGE)
    deadline = time.time() + 240
    while time.time() < deadline:
        if sqlcmd("-Q", "SELECT 1", check=False).strip():
            return
        time.sleep(2)
    raise SystemExit("SQL Server did not answer within four minutes")


def run_file(name: str) -> None:
    docker("cp", str(HERE / name), f"{NAME}:{REMOTE}/{name}")
    sqlcmd("-i", f"{REMOTE}/{name}")


def stage_csv(directory: Path, name: str) -> None:
    """Copy one CSV into the container and bulk insert it into its staging table as text."""
    docker("cp", str(directory / name), f"{NAME}:{REMOTE}/{name}")
    table = CSV_TABLES[name]
    sqlcmd("-d", "AnalyticsHub", "-Q", f"TRUNCATE TABLE {table}; BULK INSERT {table} FROM '{REMOTE}/{name}' "
           "WITH (FORMAT = 'CSV', FIRSTROW = 2, FIELDTERMINATOR = ',', ROWTERMINATOR = '0x0a', TABLOCK);")


def setup(directory: Path = DATA) -> None:
    ensure_server()
    docker("exec", NAME, "mkdir", "-p", REMOTE)
    for sql in ("01_schema.sql", "02_load.sql", "03_reports.sql"):
        run_file(sql)
    for csv_name in CSV_TABLES:
        stage_csv(directory, csv_name)
    sqlcmd("-d", "AnalyticsHub", "-Q", "EXEC etl.usp_load_all; EXEC rpt.usp_refresh_daily_mart;")


def refresh() -> None:
    sqlcmd("-d", "AnalyticsHub", "-Q", "EXEC rpt.usp_refresh_daily_mart;")


def _f(text: str) -> float | None:
    return None if text in ("NULL", "") else float(text)


def measured() -> dict:
    """The same shape as `expected_figures()`, read from the SQL Server views."""
    f = "CONVERT(varchar(50), {0}, 3)"
    t = query("SELECT gross, refunds, net, orders, ad_spend, ad_purchase_value, sessions, orders_on_session_days, " + ", ".join(f.format(c) for c in (
        "aov_cents", "refund_rate", "roas", "conversion")) + ", gap_cents, days_not_reconciling, overclaim_days, days_without, partial_runs, rows_snapshot, rows_metric, "
        "rows_connection, rows_sync_run, rows_date FROM rpt.vw_totals")[0]
    (gross, refunds, net, orders, spend, claimed, _sessions, _osd, aov_c, rr, roas, conv, gap_c, notrec, over_n, without, partial_n, r_snap, r_met, r_con, r_run, r_date) = t
    monthly = {}
    for month, n, o, ad, mom in [r for r in query(f"SELECT month_key, net, orders, ad_spend, {f.format('mom')} FROM rpt.vw_monthly ORDER BY month_key")]:
        monthly[month] = {"net": int(n) / 100, "orders": int(o), "ad": int(ad) / 100, "mom": _f(mom)}
    d, last7, mtd = query("SELECT CONVERT(varchar(10), d, 23), net_last7_cents, net_mtd_cents FROM rpt.vw_last_day")[0]
    missing: dict[str, list[str]] = defaultdict(list)
    for platform, day in query("SELECT platform, CONVERT(varchar(10), d, 23) FROM rpt.vw_missing_days ORDER BY platform, d"):
        missing[platform].append(day)
    return {
        "rows": {"Snapshot": int(r_snap), "Metric": int(r_met), "Connection": int(r_con), "SyncRun": int(r_run), "Date": int(r_date)},
        "totals": {"net": int(net) / 100, "gross": int(gross) / 100, "refunds": int(refunds) / 100, "orders": int(orders), "aov": float(aov_c) / 100,
                   "refund_rate": float(rr), "ad_spend": int(spend) / 100, "purchase_value": int(claimed) / 100, "roas": float(roas), "conversion": float(conv),
                   "gap": round(int(gap_c) / 100, 6), "not_reconcile": int(notrec), "overclaim_days": int(over_n), "days_without": int(without), "partial": int(partial_n)},
        "monthly": monthly,
        "last_day": {"date": d, "avg7": int(last7) / 100 / 7, "mtd": int(mtd) / 100},
        "overclaim": {day: int(c) / 100 for day, c in query("SELECT CONVERT(varchar(10), d, 23), over_cents FROM rpt.vw_overclaim")},
        "missing": dict(missing),
        "partial": {p: int(n) for p, n in query("SELECT platform, partial_or_failed FROM rpt.vw_sync_health")},
    }


def report(results: list[tuple[str, bool, str]], quiet: bool = False) -> int:
    bad = [r for r in results if not r[1]]
    if not quiet:
        for name, ok, detail in results:
            print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "  " + detail))
    print(f"{len(results) - len(bad)} of {len(results)} comparisons match")
    return len(bad)


def do_break() -> int:
    """Add one dollar to one day's net sales: the comparison has to notice. Then restore the day by loading the CSV again."""
    want = expected_figures()
    sqlcmd("-d", "AnalyticsHub", "-Q", "UPDATE s SET value = value + 100 FROM dbo.snapshot AS s JOIN dbo.data_source AS c ON c.connection_id = s.connection_id "
           "WHERE s.metric_key = 'net_sales' AND s.observed_on = '2026-07-15'; EXEC rpt.usp_refresh_daily_mart;")
    broken = report(compare(want, measured()), quiet=True)
    sqlcmd("-d", "AnalyticsHub", "-Q", "EXEC etl.usp_load_all; EXEC rpt.usp_refresh_daily_mart;")
    restored = report(compare(want, measured()), quiet=True)
    print(f"with one dollar added the comparison failed {broken} figures (it must be more than 0); after the reload it failed {restored} (it must be 0)")
    return 0 if broken > 0 and restored == 0 else 1


DIRTY = [  # one bad row of each kind the load procedure knows
    ("not-a-date,{c},orders,5,", "date is not yyyy-mm-dd"),
    ("2026-07-01,not-a-guid,orders,5,", "connection id is not a guid"),
    ("2026-07-01,{c},orders,five,", "value is not a whole number"),
    ("2026-07-01,11111111-1111-1111-1111-111111111111,orders,5,", "unknown connection"),
    ("2026-07-01,{c},no_such_metric,5,", "unknown metric"),
    ("2026-07-01,{c},net_sales,500,", "money without a currency"),
]


def do_dirty() -> int:
    """Stage the real file plus six bad rows (and one duplicate key): all seven must be held back with their reason and none may reach dbo.snapshot."""
    import tempfile
    shop = query("SELECT connection_id FROM dbo.data_source WHERE platform = 'shopify'")[0][0].lower()
    before = int(query("SELECT COUNT(*) FROM dbo.snapshot")[0][0])
    source = (DATA / "fact_snapshot.csv").read_text(encoding="utf-8").splitlines()
    dup = source[1].split(",")
    extra = [row.format(c=shop) for row, _ in DIRTY] + [",".join([dup[0], dup[1], dup[2], str(int(dup[3]) + 7), dup[4]])]
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "fact_snapshot.csv").write_text("\n".join(source + extra) + "\n", encoding="utf-8")
        stage_csv(Path(tmp), "fact_snapshot.csv")
    sqlcmd("-d", "AnalyticsHub", "-Q", "EXEC etl.usp_load_all;")
    after = int(query("SELECT COUNT(*) FROM dbo.snapshot")[0][0])
    held = {r[0]: int(r[1]) for r in query("SELECT reason, COUNT(*) FROM dq.quarantine GROUP BY reason")}
    want = {reason for _, reason in DIRTY} | {"duplicate key in the file"}
    ok = after == before and want <= set(held)
    print(f"snapshot rows before {before}, after {after}; quarantine reasons: {held}")
    print("every bad row was held back with its reason and none reached the table" if ok else "FAILED: a bad row got through or was not explained")
    stage_csv(DATA, "fact_snapshot.csv")  # leave the staging table as the clean file
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--break", dest="break_it", action="store_true")
    ap.add_argument("--dirty", action="store_true")
    ap.add_argument("--checks", action="store_true")
    ap.add_argument("--stop", action="store_true")
    args = ap.parse_args()
    if args.stop:
        docker("rm", "-f", NAME, check=False)
        print("container removed")
        return 0
    setup()
    if args.checks:
        for row in query("SELECT check_name, bad_count, verdict FROM dq.vw_checks"):
            print(" | ".join(row))
        return 0
    if args.break_it:
        return do_break()
    if args.dirty:
        return do_dirty()
    return 1 if report(compare(expected_figures(), measured())) else 0


if __name__ == "__main__":
    raise SystemExit(main())
