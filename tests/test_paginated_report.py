"""The paginated statement under powerbi/paginated/: the report definition is checked as XML without .NET; the render runs on Windows with the .NET 8 SDK."""
from __future__ import annotations

import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAG = ROOT / "powerbi" / "paginated"
sys.path.insert(0, str(PAG))

import check_paginated  # noqa: E402

NS = {"r": "http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition"}


def report():
    return ET.parse(PAG / "MonthlyStatement.rdlc").getroot()


def test_the_definition_groups_by_month_with_a_page_break_and_a_repeating_header():
    root = report()
    groups = {g.get("Name"): g for g in root.iter("{%s}Group" % NS["r"])}
    month = groups["Month"]
    assert month.find("r:PageBreak/r:BreakLocation", NS).text == "Between"
    assert month.find("r:GroupExpressions/r:GroupExpression", NS).text == "=Fields!Month.Value"
    repeating = [m for m in root.iter("{%s}TablixMember" % NS["r"]) if m.findtext("r:RepeatOnNewPage", namespaces=NS) == "true"]
    assert len(repeating) >= 3  # the summary header, the detail header and the month banner


def test_every_field_a_row_uses_is_in_a_dataset_and_in_the_renderer():
    root = report()
    sets = {d.get("Name"): [f.get("Name") for f in d.iter("{%s}Field" % NS["r"])] for d in root.iter("{%s}DataSet" % NS["r"])}
    assert set(sets) == {"Daily", "Monthly"}
    text = (PAG / "MonthlyStatement.rdlc").read_text(encoding="utf-8")
    import re

    used = set(re.findall(r"Fields!(\w+)\.Value", text))
    assert used <= set(sets["Daily"]) | set(sets["Monthly"])
    source = (PAG / "Render.cs").read_text(encoding="utf-8")
    for name in set(sets["Daily"]) | set(sets["Monthly"]):
        assert f'"{name}"' in source, name


def test_the_page_carries_numbers_and_the_summary_ends_with_a_page_break():
    root = report()
    text = (PAG / "MonthlyStatement.rdlc").read_text(encoding="utf-8")
    assert 'Globals!PageNumber' in text and 'Globals!TotalPages' in text
    tablix = {t.get("Name"): t for t in root.iter("{%s}Tablix" % NS["r"])}
    assert tablix["Summary"].find("r:PageBreak/r:BreakLocation", NS).text == "End"


def test_expected_figures_come_from_the_csv_files():
    want = check_paginated.expected(ROOT / "powerbi" / "data")
    assert list(want) == ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]
    assert round(sum(m["net_sales"] for m in want.values()), 2) == 328030.50
    assert sum(m["orders"] for m in want.values()) == 6911


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("dotnet") is None, reason="the Report Viewer PDF renderer needs Windows and the .NET 8 SDK")
def test_the_rendered_pdf_matches_the_csv_files_and_changed_data_fails(tmp_path):
    pdf = tmp_path / "statement.pdf"
    want = check_paginated.expected(check_paginated.DATA)
    check_paginated.render(check_paginated.DATA, pdf)
    assert all(ok for _, ok, _ in check_paginated.compare(want, pdf))
    changed = check_paginated.one_dollar_copy(tmp_path)
    pdf2 = tmp_path / "changed.pdf"
    check_paginated.render(changed, pdf2)
    assert [name for name, ok, _ in check_paginated.compare(want, pdf2) if not ok]
