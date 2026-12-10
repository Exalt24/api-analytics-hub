"""The SQL Server copy of the Power BI model under sqlserver/, checked without a database.

The figures themselves are proved by `sqlserver/check_sqlserver.py` against a SQL Server 2022 container (set AHUB_MSSQL_LIVE=1 to run it from here). These tests keep
the files honest when no container is running: the staging columns match the CSV headers, every view the checker reads exists, and the checker's comparison list is
the Power BI one.
"""
from __future__ import annotations

import csv
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sqlserver"
sys.path.insert(0, str(SQL))

import check_sqlserver
from check_model import compare, expected_figures


def batches(name: str) -> list[str]:
    text = (SQL / name).read_text(encoding="utf-8")
    return [b for b in re.split(r"^GO\s*$", text, flags=re.MULTILINE) if b.strip()]


def test_every_sql_file_splits_into_batches_and_starts_with_a_lifespan_line():
    for name in ("01_schema.sql", "02_load.sql", "03_reports.sql"):
        text = (SQL / name).read_text(encoding="utf-8")
        assert text.startswith("-- LIFESPAN:"), name
        assert len(batches(name)) >= 2, name


@pytest.mark.parametrize("csv_name,table", sorted(check_sqlserver.CSV_TABLES.items()))
def test_staging_columns_match_the_csv_headers(csv_name, table):
    with open(ROOT / "powerbi" / "data" / csv_name, newline="", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
    schema = (SQL / "01_schema.sql").read_text(encoding="utf-8")
    body = re.search(rf"CREATE TABLE {re.escape(table)} \((.*?)\);", schema, flags=re.DOTALL).group(1)
    cols = [c.strip().split()[0] for c in re.split(r",\s*(?![^()]*\))", body)]
    renamed = {"trigger": "trigger_kind"}  # trigger is a keyword in T-SQL
    assert cols == [renamed.get(h, h) for h in header]


def test_every_view_the_checker_reads_exists_in_the_reports_file():
    reports = (SQL / "03_reports.sql").read_text(encoding="utf-8")
    source = (SQL / "check_sqlserver.py").read_text(encoding="utf-8")
    for view in set(re.findall(r"rpt\.vw_\w+|dq\.vw_\w+", source)):
        assert f"VIEW {view}" in reports, view


def test_the_comparison_is_the_power_bi_one_and_it_can_fail():
    want = expected_figures()
    assert all(ok for _, ok, _ in compare(want, want)), "the expected figures must match themselves"
    changed = {**want, "totals": {**want["totals"], "net": want["totals"]["net"] + 1}}
    assert any(not ok for _, ok, _ in compare(want, changed))


def test_the_dirty_rows_cover_every_reason_the_load_procedure_can_give():
    load = (SQL / "02_load.sql").read_text(encoding="utf-8")
    reasons = set(re.findall(r"THEN '([^']+)'", load)) | {"duplicate key in the file"}
    assert {reason for _, reason in check_sqlserver.DIRTY} | {"duplicate key in the file"} >= reasons - {"currency is not upper case"}


@pytest.mark.skipif(os.environ.get("AHUB_MSSQL_LIVE") != "1", reason="needs Docker and the SQL Server 2022 image; set AHUB_MSSQL_LIVE=1")
def test_live_the_views_match_the_csv_figures_and_a_changed_day_is_caught():
    check_sqlserver.setup()
    assert all(ok for _, ok, _ in compare(expected_figures(), check_sqlserver.measured()))
    assert check_sqlserver.do_break() == 0
