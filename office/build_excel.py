"""Sample pricing workbook: XLOOKUP, a margin calculator, SUMIFS and COUNTIFS, conditional formats and a PivotTable.

Every product and order is made up. Run from the repository root: python office/build_excel.py
openpyxl writes the sheets and formulas. LibreOffice (24.8 or newer, for XLOOKUP) then adds a real PivotTable and stores the calculated values.
"""

from __future__ import annotations

import datetime as dt
import os
import random
import subprocess
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

OUT = Path(__file__).parent / "samples"
# LibreOffice's own Python on Windows; on Linux set LO_PYTHON to the system python3 that can import uno.
LO_PYTHON = os.environ.get("LO_PYTHON") or str(Path(os.environ.get("PROGRAMFILES", "")) / "LibreOffice" / "program" / "python.exe")
FLOOR = 0.35
# SKU, product, category, unit cost, list price
PRODUCTS = [
    ("CN-01", "Soy candle", "Home", 4.10, 12.00), ("CN-02", "Reed diffuser", "Home", 6.40, 16.00),
    ("CN-03", "Room spray", "Home", 2.90, 9.00), ("BD-01", "Body lotion", "Body", 5.20, 13.00),
    ("BD-02", "Hand wash", "Body", 2.60, 8.00), ("BD-03", "Body oil", "Body", 7.80, 17.00),
    ("GF-01", "Gift box small", "Gifts", 11.50, 24.00), ("GF-02", "Gift box large", "Gifts", 21.00, 42.00),
]
TIERS = [(1, 0.00), (25, 0.05), (50, 0.10), (100, 0.15)]
REGIONS = ("North", "South", "East", "West")
ORDER_DISCOUNTS = (0.0, 0.05, 0.10, 0.15, 0.25, 0.30)
HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F3A5F")
INPUT = PatternFill("solid", fgColor="FFF2CC")
RED = PatternFill("solid", bgColor="F4CCCC")
MONEY, PERCENT = '#,##0.00', '0.0%'


def orders(count: int = 120) -> list[tuple]:
    rng = random.Random(2026)
    rows = []
    for number in range(1, count + 1):
        rows.append((f"SO-{number:04d}", dt.date(2026, 9, 1) + dt.timedelta(days=rng.randrange(90)), rng.choice(REGIONS),
                     rng.choice(PRODUCTS)[0], rng.randrange(5, 120), rng.choice(ORDER_DISCOUNTS)))
    return rows


def header(sheet, titles: tuple[str, ...], widths: tuple[int, ...]) -> None:
    sheet.append(titles)
    for index, width in enumerate(widths):
        cell = sheet.cell(1, index + 1)
        cell.font, cell.fill, cell.alignment = HEAD, FILL, Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[cell.column_letter].width = width
    sheet.freeze_panes = "A2"


def lookup(key: str, column: str) -> str:
    return f'_xlfn.XLOOKUP({key},Products!$A$2:$A$9,Products!${column}$2:${column}$9,"SKU not found")'


def build(target: Path) -> None:
    book = Workbook()
    products = book.active
    products.title = "Products"
    header(products, ("SKU", "Product", "Category", "Unit cost", "List price"), (10, 18, 12, 11, 11))
    for row in PRODUCTS:
        products.append(row)
        products.cell(products.max_row, 4).number_format = products.cell(products.max_row, 5).number_format = MONEY

    sales = book.create_sheet("Sales")
    header(sales, ("Order", "Date", "Region", "SKU", "Units", "Discount", "Product", "Category", "Revenue", "Cost", "Margin", "Margin %"),
           (10, 12, 9, 8, 8, 10, 17, 10, 12, 11, 11, 10))
    for r, row in enumerate(orders(), start=2):
        sales.append([*row,
                      f"={lookup(f'D{r}', 'B')}", f"={lookup(f'D{r}', 'C')}",
                      f"=ROUND(E{r}*{lookup(f'D{r}', 'E')}*(1-F{r}),2)", f"=ROUND(E{r}*{lookup(f'D{r}', 'D')},2)",
                      f"=I{r}-J{r}", f"=IF(I{r}=0,0,K{r}/I{r})"])
        sales.cell(r, 2).number_format = "yyyy-mm-dd"
        sales.cell(r, 6).number_format = sales.cell(r, 12).number_format = PERCENT
        for column in (9, 10, 11):
            sales.cell(r, column).number_format = MONEY
    last = sales.max_row
    sales.auto_filter.ref = f"A1:L{last}"

    calc = book.create_sheet("Calculator", 0)
    calc.column_dimensions["A"].width, calc.column_dimensions["B"].width = 34, 18
    calc.column_dimensions["D"].width, calc.column_dimensions["E"].width = 16, 12
    lines = [
        ("Pricing and margin calculator", None, None),
        ("Yellow cells are inputs.", None, None),
        ("SKU", "GF-01", "@"), ("Units", 60, "0"), ("Target margin", 0.45, PERCENT), ("Margin floor", FLOOR, PERCENT),
        ("Product", f"={lookup('B3', 'B')}", "@"),
        ("Unit cost", f"={lookup('B3', 'D')}", MONEY),
        ("List price", f"={lookup('B3', 'E')}", MONEY),
        ("Volume discount", "=_xlfn.XLOOKUP(B4,$D$4:$D$7,$E$4:$E$7,0,-1)", PERCENT),
        ("Net unit price", "=ROUND(B9*(1-B10),2)", MONEY),
        ("Margin at net price", "=(B11-B8)/B11", PERCENT),
        ("Price needed for target margin", "=ROUNDUP(B8/(1-B5),2)", MONEY),
        ("Largest discount that keeps the floor", "=MAX(0,1-B8/(1-B6)/B9)", PERCENT),
        ("Quote total", "=ROUND(B4*B11,2)", MONEY),
        ("Verdict", '=IF(B12<B6,"Below floor: do not quote",IF(B12<B5,"Above floor, under target","On target"))', "@"),
    ]
    for label, value, style in lines:
        calc.append([label, value])
        if style:
            calc.cell(calc.max_row, 2).number_format = style
    calc["A1"].font = Font(bold=True, size=16)
    for cell in ("B3", "B4", "B5", "B6"):
        calc[cell].fill = INPUT
    calc["D3"], calc["E3"] = "Units from", "Discount"
    for offset, (units, discount) in enumerate(TIERS, start=4):
        calc.cell(offset, 4, units)
        calc.cell(offset, 5, discount).number_format = PERCENT
    for cell in ("D3", "E3"):
        calc[cell].font, calc[cell].fill = HEAD, FILL
    chooser = DataValidation(type="list", formula1="=Products!$A$2:$A$9", allow_blank=False)
    calc.add_data_validation(chooser)
    chooser.add("B3")
    calc.conditional_formatting.add("B12", FormulaRule(formula=["$B$12<$B$6"], fill=RED))
    sales.conditional_formatting.add(f"L2:L{last}", CellIsRule(operator="lessThan", formula=[str(FLOOR)], fill=RED))

    summary = book.create_sheet("Summary")
    header(summary, ("Region", "Orders", "Revenue", "Margin", "Margin %", "Orders under floor"), (10, 9, 13, 12, 10, 18))
    for r, region in enumerate(REGIONS, start=2):
        area = f"Sales!$C$2:$C${last}"
        summary.append([region, f"=COUNTIFS({area},A{r})", f"=SUMIFS(Sales!$I$2:$I${last},{area},A{r})",
                        f"=SUMIFS(Sales!$K$2:$K${last},{area},A{r})", f"=IF(C{r}=0,0,D{r}/C{r})",
                        f'=COUNTIFS({area},A{r},Sales!$L$2:$L${last},"<"&Calculator!$B$6)'])
        summary.cell(r, 3).number_format = summary.cell(r, 4).number_format = MONEY
        summary.cell(r, 5).number_format = PERCENT
    book.create_sheet("Pivot")
    book.properties.creator = "Daniel Alexis Cruz"
    book.save(target)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    target = OUT / "pricing-model.xlsx"
    build(target)
    subprocess.run([LO_PYTHON, str(Path(__file__).parent / "lo_pivot.py"), str(target.resolve())], check=True, timeout=240)
    print("wrote pricing-model.xlsx with its PivotTable")


if __name__ == "__main__":
    main()
