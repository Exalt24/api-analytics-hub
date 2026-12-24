"""Run by LibreOffice's own Python: add a PivotTable (revenue by region and category) to the workbook, calculate it and save it as .xlsx."""

import contextlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import uno
from com.sun.star.beans import PropertyValue
from com.sun.star.sheet.DataPilotFieldOrientation import COLUMN, DATA, ROW
from com.sun.star.sheet.GeneralFunction import SUM
from com.sun.star.table import CellAddress, CellRangeAddress


def prop(name, value):
    item = PropertyValue()
    item.Name, item.Value = name, value
    return item


def main(path: str) -> None:
    profile = Path(tempfile.mkdtemp()).as_uri()
    office = subprocess.Popen([shutil.which("soffice", path=str(Path(sys.executable).parent)) or "soffice", f"-env:UserInstallation={profile}", "--headless",
                               "--norestore", "--accept=pipe,name=officesamples;urp;"])
    try:
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
        for attempt in range(120):
            try:
                context = resolver.resolve("uno:pipe,name=officesamples;urp;StarOffice.ComponentContext")
                break
            except Exception:  # noqa: BLE001 (UNO raises its own types until the office is up)
                time.sleep(0.25)
        else:
            raise SystemExit("LibreOffice did not start")
        desktop = context.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", context)
        url = Path(path).as_uri()
        book = desktop.loadComponentFromURL(url, "_blank", 0, (prop("Hidden", True),))
        sheets = book.Sheets
        sales, pivot = sheets.getByName("Sales"), sheets.getByName("Pivot")
        cursor = sales.createCursor()
        cursor.gotoEndOfUsedArea(False)
        source = CellRangeAddress()
        source.Sheet, source.StartColumn, source.StartRow = sales.RangeAddress.Sheet, 0, 0
        source.EndColumn, source.EndRow = 11, cursor.RangeAddress.EndRow
        tables = pivot.DataPilotTables
        layout = tables.createDataPilotDescriptor()
        layout.SourceRange = source
        fields = layout.DataPilotFields
        for index, orientation in ((2, ROW), (7, COLUMN), (8, DATA)):
            field = fields.getByIndex(index)
            field.Orientation = orientation
            if orientation == DATA:
                field.Function = SUM
        layout.ShowFilterButton = False
        anchor = CellAddress()
        anchor.Sheet, anchor.Column, anchor.Row = pivot.RangeAddress.Sheet, 0, 2
        tables.insertNewByName("RevenueByRegion", anchor, layout)
        pivot.getCellRangeByName("A1").String = "Revenue by region and category (PivotTable over the Sales sheet)"
        pivot.Columns.getByIndex(0).Width = 4200
        for index in range(1, 5):
            pivot.Columns.getByIndex(index).Width = 2800
        book.calculateAll()
        book.storeToURL(url, (prop("FilterName", "Calc MS Excel 2007 XML"),))
        book.close(True)
    finally:
        with contextlib.suppress(Exception):
            desktop.terminate()
        try:
            office.wait(timeout=30)
        except subprocess.TimeoutExpired:
            office.kill()


if __name__ == "__main__":
    main(sys.argv[1])
