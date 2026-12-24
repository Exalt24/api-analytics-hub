"""Builds the sample Word handbook (styles, numbered sections, tables, a table of contents and tracked changes) and its .dotx template.

Every business, person and figure in the document is made up. Run from the repository root: python office/build_word.py
The page numbers in the table of contents are read from a LibreOffice render, then written into the field's cached result.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from pypdf import PdfReader

OUT = Path(__file__).parent / "samples"
# SOFFICE_DIR overrides; otherwise the PATH, then the usual Windows install folder.
SOFFICE = (shutil.which("soffice", path=os.environ.get("SOFFICE_DIR")) or shutil.which("soffice")
           or str(Path(os.environ.get("PROGRAMFILES", "")) / "LibreOffice" / "program" / "soffice.exe"))
INK = RGBColor(0x1F, 0x3A, 0x5F)
STAMP = dt.datetime(2026, 12, 24, 9, 0, 0).strftime("%Y-%m-%dT%H:%M:%SZ")
REVIEWER = "Reviewer"
NEW_PAGE = ("Preparing documents", "PDF files and signatures")


def el(tag: str, **attrs) -> OxmlElement:
    node = OxmlElement(tag)
    for key, value in attrs.items():
        node.set(qn(key.replace("_", ":", 1)), str(value))
    return node


def text_run(text: str, tag: str = "w:t"):
    run = el("w:r")
    body = el(tag)
    body.text = text
    body.set(qn("xml:space"), "preserve")
    run.append(body)
    return run


class Tracker:
    """Adds real Word revisions, so Review > Accept or Reject works on them."""

    def __init__(self) -> None:
        self.next_id = 100

    def _mark(self, tag: str):
        self.next_id += 1
        return el(tag, w_id=self.next_id, w_author=REVIEWER, w_date=STAMP)

    def replace(self, paragraph, before: str, old: str, new: str, after: str) -> None:
        paragraph._p.append(text_run(before))
        if old:
            removed = self._mark("w:del")
            removed.append(text_run(old, "w:delText"))
            paragraph._p.append(removed)
        if new:
            added = self._mark("w:ins")
            added.append(text_run(new))
            paragraph._p.append(added)
        paragraph._p.append(text_run(after))


def field(paragraph, instruction: str, cached: str) -> None:
    for kind in ("begin", "instr", "separate", "cached", "end"):
        run = el("w:r")
        if kind == "instr":
            node = el("w:instrText")
            node.text = f" {instruction} "
            node.set(qn("xml:space"), "preserve")
        elif kind == "cached":
            node = el("w:t")
            node.text = cached
        else:
            node = el("w:fldChar", w_fldCharType=kind)
        run.append(node)
        paragraph._p.append(run)


def set_styles(doc) -> None:
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    for name, size in (("Title", 26), ("Heading 1", 16), ("Heading 2", 13)):
        style = doc.styles[name]
        style.font.name, style.font.size, style.font.color.rgb = "Calibri", Pt(size), INK
    doc.styles["Heading 1"].paragraph_format.space_before = Pt(18)
    callout = doc.styles.add_style("Callout", WD_STYLE_TYPE.PARAGRAPH)
    callout.base_style = normal
    callout.paragraph_format.left_indent = callout.paragraph_format.right_indent = Inches(0.25)
    ppr = callout.element.get_or_add_pPr()
    borders = el("w:pBdr")
    borders.append(el("w:left", w_val="single", w_sz=18, w_space=8, w_color="1F3A5F"))
    ppr.insert(0, borders)
    for level in (1, 2):
        toc = doc.styles.add_style(f"toc {level}", WD_STYLE_TYPE.PARAGRAPH)
        toc.base_style = normal
        toc.paragraph_format.left_indent = Inches(0.25 * (level - 1))
        toc.paragraph_format.space_after = Pt(2)
        toc.paragraph_format.tab_stops.add_tab_stop(Inches(6.3), alignment=2, leader=1)


def table(doc, rows: list[tuple[str, ...]], widths: tuple[float, ...]) -> None:
    grid = doc.add_table(rows=len(rows), cols=len(rows[0]), style="Light Grid Accent 1")
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            grid.cell(r, c).text = value
            grid.cell(r, c).width = Inches(widths[c])
    grid.rows[0]._tr.get_or_add_trPr().append(el("w:tblHeader"))
    doc.add_paragraph()


SECTIONS: list[tuple[str, list[tuple[str, list]]]] = [
    ("Purpose and scope", [
        ("Who this is for", [
            ("Northfield Studio is a made-up design business used for this sample. This handbook tells an administrator how a job moves "
            "from a first enquiry to a closed invoice, where each file lives and who approves what."),
            ("callout", "If a step here disagrees with a signed agreement, the agreement wins. Raise the difference with the office lead the same day."),
        ]),
        ("How to use it", [
            "Read sections two and three before your first week. The tables are the working reference and the paragraphs around them explain the reasons.",
        ]),
    ]),
    ("Handling a new enquiry", [
        ("First reply", [
            ("tracked", "Acknowledge every enquiry within ", "two working days", "one working day", ". Say what happens next and by when."),
            "Record the enquiry in the register before replying, so that a second person can pick it up if you are away.",
        ]),
        ("The register", [
            ("table", [("Field", "What to enter", "Required"), ("Reference", "Year and running number", "Yes"),
                       ("Contact", "Name and email address", "Yes"), ("Request", "One sentence in the client's words", "Yes"),
                       ("Budget", "Figure given, or blank", "No"), ("Next step", "Action, owner and date", "Yes")], (1.4, 3.6, 0.9)),
        ]),
    ]),
    ("Preparing documents", [
        ("Naming and versions", [
            "Name a file with the reference, the document type and a version number, for example 2026-014 proposal v2. Never save over a version that has been sent.",
            ("table", [("Document", "Template", "Approver"), ("Proposal", "Proposal template", "Office lead"),
                       ("Agreement", "Service agreement", "Director"), ("Invoice", "Invoice template", "Bookkeeper")], (1.6, 2.8, 1.5)),
        ]),
        ("Checking an AI draft", [
            "An assistant such as Claude or ChatGPT may write the first draft. Treat every name, date, figure and product claim in it as unchecked.",
            ("tracked", "Check each fact against ", "the draft itself", "its source", " before the document goes for approval."),
            "Note what you corrected in the version log, so the next person learns where the drafts tend to go wrong.",
        ]),
        ("Accessibility", [
            "Use the heading styles instead of bold text, give every table a header row that repeats across pages, and write link text that says where it goes.",
        ]),
    ]),
    ("PDF files and signatures", [
        ("Sending a pack", [
            "Combine the proposal and the intake form into one PDF, check the page order, and send a single attachment. Keep the editable originals in the job folder.",
            ("tracked", "Send agreements for signature as ", "", "a PDF with form fields and ", "a signature field, never as an editable Word file."),
        ]),
        ("After signing", [
            "Open the signed file, confirm the signature panel reports no changes since signing, and store it read only beside the unsigned copy.",
        ]),
    ]),
    ("Closing a job", [
        ("Checklist", [
            ("table", [("Step", "Owner", "Done when"), ("Final files delivered", "Designer", "Client confirms receipt"),
                       ("Invoice sent", "Administrator", "Invoice number recorded"), ("Folder archived", "Administrator", "Moved to the archive drive"),
                       ("Register updated", "Administrator", "Status shows closed")], (2.2, 1.6, 2.1)),
            "A job stays open until every row is done. Review open jobs on the first working day of each week.",
        ]),
    ]),
]


def build(pages: dict[str, int]):
    doc = docx.Document()
    set_styles(doc)
    tracker = Tracker()
    page = doc.sections[0]
    page.page_width, page.page_height = Inches(8.5), Inches(11)
    page.left_margin = page.right_margin = Inches(1)
    page.header.paragraphs[0].text = "Northfield Studio (sample business)    Office handbook"
    footer = page.footer.paragraphs[0]
    footer.alignment = 1
    footer.add_run("Page ")
    field(footer, "PAGE", "1")

    doc.add_paragraph("Office handbook", style="Title")
    doc.add_paragraph("A sample document with made-up content. Version 3, shown with two weeks of tracked edits.")
    doc.add_paragraph("Contents").runs[0].bold = True

    headings = [item for title, subs in SECTIONS for item in [(1, title), *[(2, sub) for sub, _ in subs]]]
    entries = []
    for index, (level, title) in enumerate(headings):
        entry = doc.add_paragraph(style=f"toc {level}")
        if index == 0:
            for part in (el("w:fldChar", w_fldCharType="begin"), None, el("w:fldChar", w_fldCharType="separate")):
                run = el("w:r")
                if part is None:
                    part = el("w:instrText")
                    part.text = ' TOC \\o "1-2" \\h \\z \\u '
                    part.set(qn("xml:space"), "preserve")
                run.append(part)
                entry._p.append(run)
        link = el("w:hyperlink", w_anchor=f"_Toc{index:04d}")
        link.append(text_run(title))
        tab = el("w:r")
        tab.append(el("w:tab"))
        link.append(tab)
        link.append(text_run(str(pages.get(title, 1))))
        entry._p.append(link)
        entries.append(entry)
    end = el("w:r")
    end.append(el("w:fldChar", w_fldCharType="end"))
    entries[-1]._p.append(end)
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    bookmark = 0

    def heading(title: str, level: int) -> None:
        nonlocal bookmark
        paragraph = doc.add_heading(title, level)
        paragraph._p.insert(1, el("w:bookmarkStart", w_id=bookmark, w_name=f"_Toc{bookmark:04d}"))
        paragraph._p.append(el("w:bookmarkEnd", w_id=bookmark))
        bookmark += 1

    for title, subsections in SECTIONS:
        heading(title, 1)
        if title in NEW_PAGE:
            doc.paragraphs[-1].paragraph_format.page_break_before = True
        for subtitle, blocks in subsections:
            heading(subtitle, 2)
            for block in blocks:
                if isinstance(block, str):
                    doc.add_paragraph(block)
                elif block[0] == "callout":
                    doc.add_paragraph(block[1], style="Callout")
                elif block[0] == "table":
                    table(doc, block[1], block[2])
                else:
                    tracker.replace(doc.add_paragraph(), *block[1:])
    doc.core_properties.author = "Daniel Alexis Cruz"
    doc.core_properties.title = "Office handbook (sample)"
    doc.core_properties.created = doc.core_properties.modified = dt.datetime(2026, 12, 24, 9, 0, 0)
    return doc


def to_pdf(source: Path, folder: Path) -> Path:
    profile = (folder / "lo-profile").as_uri()
    subprocess.run([SOFFICE, f"-env:UserInstallation={profile}", "--headless", "--convert-to", "pdf", "--outdir", str(folder), str(source)],
                   check=True, capture_output=True, timeout=180)
    return folder / (source.stem + ".pdf")


def heading_pages(pdf: Path) -> dict[str, int]:
    """The first page after the contents page on which each heading stands on a line of its own."""
    pages: dict[str, int] = {}
    titles = [name for title, subs in SECTIONS for name in (title, *[sub for sub, _ in subs])]
    for number, sheet in enumerate(PdfReader(pdf).pages, start=1):
        if number == 1:
            continue
        lines = {line.strip() for line in sheet.extract_text().splitlines()}
        for title in titles:
            if title in lines:
                pages.setdefault(title, number)
    missing = [t for t in titles if t not in pages]
    if missing:
        raise SystemExit(f"headings not found in the render: {missing}")
    return pages


def as_template(source: Path, target: Path) -> None:
    """A .dotx is the same package with the template content type. The body is emptied to one heading so a new file starts clean."""
    blank = docx.Document(source)
    body = blank.element.body
    for child in list(body):
        if child.tag != qn("w:sectPr"):
            body.remove(child)
    blank.add_heading("Heading", 1)
    blank.add_paragraph("Body text.")
    with tempfile.TemporaryDirectory() as folder:
        middle = Path(folder) / "t.docx"
        blank.save(middle)
        with zipfile.ZipFile(middle) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
            for item in old.infolist():
                data = old.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    data = data.replace(b"wordprocessingml.document.main+xml", b"wordprocessingml.template.main+xml")
                new.writestr(item, data)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    target = OUT / "office-handbook.docx"
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        build({}).save(target)
        pages = heading_pages(to_pdf(target, folder))
        build(pages).save(target)
        rendered = to_pdf(target, folder)
        if heading_pages(rendered) != pages:
            raise SystemExit("page numbers moved between the two passes")
        shutil.copy(rendered, OUT / "office-handbook.pdf")
    as_template(target, OUT / "office-template.dotx")
    print(f"wrote {target.name}, office-handbook.pdf ({len(PdfReader(OUT / 'office-handbook.pdf').pages)} pages), office-template.dotx")


if __name__ == "__main__":
    main()
