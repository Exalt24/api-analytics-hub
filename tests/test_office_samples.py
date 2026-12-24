"""Reads the committed Word, PDF and Excel samples in office/samples back and checks what each one is meant to show.

The expected figures are worked out here from the workbook's own input cells, not copied from its formulas.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import docx
import openpyxl
import pytest
from docx.oxml.ns import qn
from pypdf import PdfReader

SAMPLES = Path(__file__).resolve().parents[1] / "office" / "samples"


def test_word_has_styles_contents_tables_and_tracked_changes():
    document = docx.Document(SAMPLES / "office-handbook.docx")
    styles = {p.style.name for p in document.paragraphs}
    assert {"Title", "Heading 1", "Heading 2", "Callout", "toc 1", "toc 2"} <= styles
    body = document.element.body
    assert any("TOC" in (node.text or "") for node in body.iter(qn("w:instrText")))
    anchors = {link.get(qn("w:anchor")) for link in body.iter(qn("w:hyperlink"))}
    bookmarks = {mark.get(qn("w:name")) for mark in body.iter(qn("w:bookmarkStart"))}
    assert anchors and anchors <= bookmarks
    assert len(list(body.iter(qn("w:ins")))) == 3
    assert len(list(body.iter(qn("w:del")))) == 2
    assert len(document.tables) == 3
    assert all(t.rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None for t in document.tables)


def test_template_is_a_template():
    with zipfile.ZipFile(SAMPLES / "office-template.dotx") as package:
        assert b"wordprocessingml.template.main+xml" in package.read("[Content_Types].xml")
    assert len(PdfReader(SAMPLES / "office-handbook.pdf").pages) == 4


def test_form_fields_are_fillable_and_the_filled_copy_holds_the_values():
    empty = PdfReader(SAMPLES / "intake-form.pdf").get_fields()
    assert set(empty) == {"client_name", "email", "service", "start_note", "agreed"}
    filled = PdfReader(SAMPLES / "intake-form-filled.pdf").get_fields()
    assert filled["client_name"]["/V"] == "Sample Client"
    assert filled["agreed"]["/V"] == "/Yes"


def test_text_correction_removed_the_old_line():
    text = PdfReader(SAMPLES / "intake-form-corrected.pdf").pages[0].extract_text()
    assert "within 7 days" in text
    assert "within 14 days" not in text


def test_merged_pack_and_split_parts():
    def pages(name):
        return [page.extract_text() for page in PdfReader(SAMPLES / name).pages]

    pack = pages("client-pack.pdf")
    assert pack == pages("client-pack-part-1-handbook.pdf") + pages("client-pack-part-2-form.pdf")
    assert len(pack) == 5 and "Client intake form" in pack[-1]


def test_signed_copy_verifies():
    pytest.importorskip("pyhanko")
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature

    with (SAMPLES / "intake-form-signed.pdf").open("rb") as handle:
        signature = PdfFileReader(handle, strict=False).embedded_signatures[0]
        status = validate_pdf_signature(signature)
        assert status.intact and status.valid
        assert signature.field_name == "client_signature"


@pytest.fixture(scope="module")
def books():
    path = SAMPLES / "pricing-model.xlsx"
    return path, openpyxl.load_workbook(path), openpyxl.load_workbook(path, data_only=True)


def test_sales_rows_use_xlookup_and_their_values_match_a_recalculation(books):
    _, formulas, values = books
    products = {r[0]: r for r in values["Products"].iter_rows(min_row=2, values_only=True)}
    assert "XLOOKUP" in formulas["Sales"]["G2"].value
    rows = list(values["Sales"].iter_rows(min_row=2, values_only=True))
    assert len(rows) == 120
    for _, _, _, sku, units, discount, name, category, revenue, cost, margin, _ in rows:
        _, product, group, unit_cost, list_price = products[sku]
        assert (name, category) == (product, group)
        assert revenue == pytest.approx(units * list_price * (1 - discount), abs=0.006)
        assert cost == pytest.approx(units * unit_cost, abs=0.006)
        assert margin == pytest.approx(revenue - cost, abs=1e-6)


def test_calculator_figures(books):
    calc = books[2]["Calculator"]
    units, target, floor = calc["B4"].value, calc["B5"].value, calc["B6"].value
    cost, price = calc["B8"].value, calc["B9"].value
    discount = max(d for start, d in ((1, 0), (25, 0.05), (50, 0.10), (100, 0.15)) if units >= start)
    net = round(price * (1 - discount), 2)
    assert calc["B10"].value == discount
    assert calc["B11"].value == net
    assert calc["B12"].value == pytest.approx((net - cost) / net)
    assert (cost / (1 - target)) <= calc["B13"].value < cost / (1 - target) + 0.01
    assert calc["B14"].value == pytest.approx(1 - cost / (1 - floor) / price)
    assert calc["B16"].value == "On target"


def test_pivot_table_matches_the_sales_sheet_and_conditional_formats_exist(books):
    path, formulas, values = books
    with zipfile.ZipFile(path) as package:
        assert any(n.startswith("xl/pivotTables/pivotTable") for n in package.namelist())
    totals: dict[str, float] = {}
    for row in values["Sales"].iter_rows(min_row=2, values_only=True):
        totals[row[2]] = totals.get(row[2], 0) + row[8]
    shown = {r[0]: r[4] for r in values["Pivot"].iter_rows(values_only=True) if r[0] in totals}
    assert shown == pytest.approx(totals)
    assert len(formulas["Sales"].conditional_formatting) == 1
    assert len(formulas["Calculator"].conditional_formatting) == 1
