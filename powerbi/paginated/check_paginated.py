"""Renders the paginated statement to a PDF and compares what is printed on its pages with figures worked out from the CSV files.

    python powerbi/paginated/check_paginated.py                 # render with dotnet, read the PDF, compare
    python powerbi/paginated/check_paginated.py --one-dollar    # the same check against data with one dollar added to one day: it must fail

The report is `MonthlyStatement.rdlc` (RDL 2016 schema: a summary table, then a table grouped by month with a page break between months, a header row
that repeats on every page, a month total row, page numbers and a bookmark per month). `Render.cs` fills its two datasets from the CSV files and renders
it with the Report Viewer engine (the NuGet package ReportViewerCore.NETCore), so it needs the .NET 8 SDK and no Power BI service.
"""
from __future__ import annotations

import argparse
import csv
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date
from pathlib import Path

from pypdf import PdfReader

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
KEYS = ("net_sales", "orders", "ad_spend", "ad_purchase_value", "sessions")
MONEY = {"net_sales", "ad_spend", "ad_purchase_value"}


def expected(data_dir: Path) -> dict[str, dict[str, float]]:
    """Per month and metric, the figure the report should print: money in dollars, from integer cents."""
    months: dict[str, dict[str, float]] = defaultdict(lambda: dict.fromkeys(KEYS, 0.0))
    with open(data_dir / "fact_snapshot.csv", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            key = row["metric_key"]
            if key not in KEYS:
                continue
            value = float(row["value"]) / (100 if key in MONEY else 1)
            months[row["observed_on"][:7]][key] += value
    return dict(sorted(months.items()))


def money(x: float) -> str:
    return f"${x:,.2f}"


def whole(x: float) -> str:
    return f"{x:,.0f}"


def render(data_dir: Path, pdf: Path) -> None:
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise SystemExit("the .NET 8 SDK is not installed (dotnet not found)")
    subprocess.run(
        [dotnet, "run", "--project", str(HERE / "Render.csproj"), "--", str(data_dir), str(HERE / "MonthlyStatement.rdlc"), str(pdf)],
        check=True, capture_output=True, text=True, timeout=600,
    )


def compare(want: dict[str, dict[str, float]], pdf: Path) -> list[tuple[str, bool, str]]:
    reader = PdfReader(str(pdf))
    pages = [(p.extract_text() or "") for p in reader.pages]
    out: list[tuple[str, bool, str]] = []
    out.append(("one summary page plus one page per month", len(pages) == 1 + len(want), f"{len(pages)} pages, {len(want)} months"))

    marks = [m.title for m in reader.outline]
    labels = [date.fromisoformat(m + "-01").strftime("%B %Y") for m in want]
    out.append(("a bookmark for every month", marks == labels, ", ".join(marks)))

    def numbers(m: dict[str, float]) -> list[str]:
        return [money(m["net_sales"]), whole(m["orders"]), money(m["ad_spend"]), money(m["ad_purchase_value"]), whole(m["sessions"])]

    summary = pages[0]
    for month, label in zip(want, labels):
        figs = numbers(want[month])
        out.append((f"summary row {label}", label in summary and all(f in summary for f in figs), " ".join(figs)))

    for i, (month, label) in enumerate(zip(want, labels), start=1):
        text = pages[i]
        figs = numbers(want[month])
        total_at = text.find("Month total")
        out.append((f"page {i + 1} is {label}", label in text and total_at > 0, ""))
        out.append((f"page {i + 1} month total row", total_at > 0 and all(f in text[total_at:] for f in figs), " ".join(figs)))
        out.append((f"page {i + 1} header row repeats", all(h in text for h in ("Net sales", "Orders", "Ad spend", "Sessions")), ""))
        out.append((f"page {i + 1} has the page number", f"Page {i + 1} of {len(pages)}" in text, ""))

    all_net = sum(m["net_sales"] for m in want.values())
    all_roas = sum(m["ad_purchase_value"] for m in want.values()) / sum(m["ad_spend"] for m in want.values())
    out.append(("grand total net sales on the summary page", money(all_net) in summary, money(all_net)))
    out.append(("grand total ROAS on the summary page", f"{all_roas:.2f}" in summary, f"{all_roas:.2f}"))
    return out


def one_dollar_copy(work: Path) -> Path:
    """A copy of the data folder with one dollar added to one day's net sales."""
    copy_dir = work / "data"
    shutil.copytree(DATA, copy_dir)
    path = copy_dir / "fact_snapshot.csv"
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    for row in rows[1:]:
        if row[2] == "net_sales" and row[0] == "2026-08-10":
            row[3] = str(int(float(row[3])) + 100)
            break
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, lineterminator="\n").writerows(rows)
    return copy_dir


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--one-dollar", action="store_true", help="render data with one dollar added to one day and compare with the original figures")
    ap.add_argument("--keep", help="write the PDF to this path")
    args = ap.parse_args()

    want = expected(DATA)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        data_dir = one_dollar_copy(work) if args.one_dollar else DATA
        pdf = Path(args.keep) if args.keep else work / "statement.pdf"
        render(data_dir, pdf)
        results = compare(want, pdf)

    failed = [r for r in results if not r[1]]
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    print(f"{len(results) - len(failed)} of {len(results)} comparisons match")
    if args.one_dollar:
        print("the check can fail" if failed else "the check did NOT fail on changed data")
        return 0 if failed else 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
