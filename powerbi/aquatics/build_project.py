#!/usr/bin/env python
# LIFESPAN: permanent (writes the aquatics Power BI project and its CSV files; run again when a mart or a measure changes)
"""Write the aquatics Power BI project: the data files read from one company's mart views, and the model and report files, in the same style as powerbi/AnalyticsHub.

    python powerbi/aquatics/build_project.py --export harbor    # needs the warehouse (analytics-engineering/README.md); writes powerbi/aquatics/data/*.csv
    python powerbi/aquatics/build_project.py                      # rewrites the model and report files from the tables below, no database
    python powerbi/aquatics/build_project.py --check              # compares the files on disk with what this script would write, no database

The CSV files are read as the company's own reader role (`aq_t_<company>_reader`, see analytics-engineering/aquatics/tenant_access.py), so the report holds what that
company is allowed to see and nothing of another company. The model is TMDL and the report is PBIR, both plain text, so a change shows up in a diff. The files were checked
offline (test_powerbi_aquatics.py: every column, relationship, measure and visual field is looked up, and the figures in the CSV files are tied back to the generator).
They have not been opened in Power BI Desktop, and there is no .pbix for this project.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MODEL = HERE / "AquaticsHub.SemanticModel"
REPORT = HERE / "AquaticsHub.Report"
DATA = HERE / "data"
DEFAULT_COMPANY = "harbor"

# column kinds: (tmdl dataType, tmdl extra lines, M type)
KINDS = {
    "text": ("string", [], "type text"),
    "int": ("int64", ["formatString: 0"], "Int64.Type"),
    "num": ("double", ["formatString: 0.00"], "type number"),
    "date": ("dateTime", ["formatString: yyyy-mm-dd"], "type date"),
    "bool": ("boolean", [], "type logical"),
}

# name, csv file, mart view, columns (mart column, model name, kind, hidden), measures (name, DAX, format, folder, description)
TABLES = [
    dict(name="Location", csv="dim_location.csv", mart="dim_location", cols=[
        ("location_id", "LocationId", "text", False), ("location_name", "LocationName", "text", False), ("city", "City", "text", False), ("state", "State", "text", False)],
        measures=[]),
    dict(name="Retention", csv="fct_enrolment_retention.csv", mart="fct_enrolment_retention", cols=[
        ("location_id", "LocationId", "text", True), ("level", "Level", "text", False), ("term_id", "TermId", "text", False), ("term_start", "TermStart", "date", True),
        ("classes", "Classes", "int", True), ("capacity", "Capacity", "int", True), ("children_enrolled", "ChildrenEnrolled", "int", True), ("children_waitlisted", "ChildrenWaitlisted", "int", True),
        ("dropped_mid_term", "DroppedMidTerm", "int", True), ("fees_cents", "FeesCents", "int", True), ("next_term_exists", "NextTermExists", "bool", True), ("returned_next_term", "ReturnedNextTerm", "int", True)],
        measures=[
            ("Children Enrolled", "SUM ( Retention[ChildrenEnrolled] )", "#,0", "Swim school", "Children enrolled, counted once per location, level and term."),
            ("Children Waitlisted", "SUM ( Retention[ChildrenWaitlisted] )", "#,0", "Swim school", "Children on a waitlist for a class of that level and term."),
            ("Class Capacity", "SUM ( Retention[Capacity] )", "#,0", "Swim school", ""),
            ("Fill Rate", "DIVIDE ( [Children Enrolled], [Class Capacity] )", "0.0%", "Swim school", "Children enrolled over places offered."),
            ("Retention Rate", "DIVIDE ( CALCULATE ( SUM ( Retention[ReturnedNextTerm] ), Retention[NextTermExists] = TRUE () ), CALCULATE ( SUM ( Retention[ChildrenEnrolled] ), Retention[NextTermExists] = TRUE () ) )",
             "0.0%", "Swim school", "The share of a term's children who enrolled again the next term. The newest term has no next term yet and is left out, never counted as zero."),
            ("Swim School Fees", "DIVIDE ( SUM ( Retention[FeesCents] ), 100 )", "\"$\"#,0", "Swim school", "Class fees by enrolment, in dollars; invoiced revenue is in the Revenue table."),
        ]),
    dict(name="GuardCoverage", csv="fct_guard_coverage_daily.csv", mart="fct_guard_coverage_daily", cols=[
        ("pool_id", "PoolId", "text", False), ("location_id", "LocationId", "text", True), ("shift_date", "ShiftDate", "date", True), ("slots_required", "SlotsRequired", "int", True),
        ("slots_worked", "SlotsWorked", "int", True), ("slots_no_show", "SlotsNoShow", "int", True), ("slots_unfilled", "SlotsUnfilled", "int", True),
        ("hours_required", "HoursRequired", "num", True), ("hours_worked", "HoursWorked", "num", True), ("hours_gap", "HoursGap", "num", True), ("has_gap", "HasGap", "bool", True)],
        measures=[
            ("Hours Required", "SUM ( GuardCoverage[HoursRequired] )", "#,0", "Lifeguard staffing", ""),
            ("Hours Worked", "SUM ( GuardCoverage[HoursWorked] )", "#,0", "Lifeguard staffing", ""),
            ("Hours Gap", "SUM ( GuardCoverage[HoursGap] )", "#,0", "Lifeguard staffing", "Hours that were scheduled and not worked, from no shows and unfilled shifts."),
            ("Guard Coverage", "DIVIDE ( [Hours Worked], [Hours Required] )", "0.0%", "Lifeguard staffing", "Hours worked over hours required."),
            ("Gap Days", "COALESCE ( CALCULATE ( COUNTROWS ( GuardCoverage ), GuardCoverage[HasGap] = TRUE () ), 0 )", "#,0", "Lifeguard staffing", "Pool days with at least one hour not covered."),
            ("No Shows", "SUM ( GuardCoverage[SlotsNoShow] )", "#,0", "Lifeguard staffing", ""),
            ("Unfilled Shifts", "SUM ( GuardCoverage[SlotsUnfilled] )", "#,0", "Lifeguard staffing", ""),
        ]),
    dict(name="InstructorCoverage", csv="fct_instructor_coverage_daily.csv", mart="fct_instructor_coverage_daily", cols=[
        ("location_id", "LocationId", "text", True), ("session_date", "SessionDate", "date", True), ("sessions_scheduled", "SessionsScheduled", "int", True), ("sessions_held", "SessionsHeld", "int", True),
        ("sessions_cancelled_weather", "SessionsCancelledWeather", "int", True), ("sessions_cancelled_no_instructor", "SessionsCancelledNoInstructor", "int", True), ("has_gap", "HasGap", "bool", True)],
        measures=[
            ("Sessions Scheduled", "SUM ( InstructorCoverage[SessionsScheduled] )", "#,0", "Swim school", ""),
            ("Sessions Held", "SUM ( InstructorCoverage[SessionsHeld] )", "#,0", "Swim school", ""),
            ("Sessions Cancelled No Instructor", "SUM ( InstructorCoverage[SessionsCancelledNoInstructor] )", "#,0", "Swim school", "Lessons cancelled because no instructor could cover them (weather cancellations are separate)."),
            ("Instructor Gap Days", "COALESCE ( CALCULATE ( COUNTROWS ( InstructorCoverage ), InstructorCoverage[HasGap] = TRUE () ), 0 )", "#,0", "Swim school", ""),
        ]),
    dict(name="Certification", csv="fct_certifications.csv", mart="fct_certifications", cols=[
        ("certification_id", "CertificationId", "text", True), ("staff_id", "StaffId", "text", False), ("staff_role", "StaffRole", "text", False), ("location_id", "LocationId", "text", True),
        ("cert_type", "CertType", "text", False), ("issued_on", "IssuedOn", "date", False), ("expires_on", "ExpiresOn", "date", False), ("days_to_expiry", "DaysToExpiry", "int", False), ("cert_status", "CertStatus", "text", False)],
        measures=[
            ("Certifications", "COUNTROWS ( Certification )", "#,0", "Certifications", ""),
            ("Expiring In 30 Days", "COALESCE ( CALCULATE ( COUNTROWS ( Certification ), Certification[CertStatus] = \"expires_in_30_days\" ), 0 )", "#,0", "Certifications", "Certifications still valid today that run out within 30 days."),
            ("Expired", "COALESCE ( CALCULATE ( COUNTROWS ( Certification ), Certification[CertStatus] = \"expired\" ), 0 )", "#,0", "Certifications", ""),
            ("Expiring In 31 To 90 Days", "COALESCE ( CALCULATE ( COUNTROWS ( Certification ), Certification[CertStatus] = \"expires_in_31_to_90_days\" ), 0 )", "#,0", "Certifications", ""),
            ("Needs Renewal Flag", "IF ( [Expiring In 30 Days] + [Expired] > 0, 1 )", "0", "Certifications", "One when a certification is expired or expires within 30 days. Blank otherwise, so a table lists only the ones to chase."),
        ]),
    dict(name="Revenue", csv="fct_revenue_monthly.csv", mart="fct_revenue_monthly", cols=[
        ("line", "Line", "text", False), ("location_id", "LocationId", "text", True), ("month_start", "MonthStart", "date", True), ("invoices", "Invoices", "int", True),
        ("invoiced_cents", "InvoicedCents", "int", True), ("paid_cents", "PaidCents", "int", True), ("open_cents", "OpenCents", "int", True), ("voided_invoices", "VoidedInvoices", "int", True)],
        measures=[
            ("Invoiced", "DIVIDE ( SUM ( Revenue[InvoicedCents] ), 100 )", "\"$\"#,0", "Revenue", "Invoiced amount without the voided invoices, in dollars."),
            ("Paid", "DIVIDE ( SUM ( Revenue[PaidCents] ), 100 )", "\"$\"#,0", "Revenue", ""),
            ("Open Balance", "DIVIDE ( SUM ( Revenue[OpenCents] ), 100 )", "\"$\"#,0", "Revenue", "Invoiced and not yet paid."),
            ("Invoice Count", "SUM ( Revenue[Invoices] )", "#,0", "Revenue", ""),
            ("Voided Invoices", "SUM ( Revenue[VoidedInvoices] )", "#,0", "Revenue", ""),
        ]),
    dict(name="Technician", csv="fct_technician_monthly.csv", mart="fct_technician_monthly", cols=[
        ("technician_staff_id", "TechnicianId", "text", False), ("month_start", "MonthStart", "date", True), ("visits", "Visits", "int", True), ("scheduled_visits", "ScheduledVisits", "int", True),
        ("repeat_visits", "RepeatVisits", "int", True), ("emergency_visits", "EmergencyVisits", "int", True), ("working_days", "WorkingDays", "int", True), ("out_of_range_visits", "OutOfRangeVisits", "int", True)],
        measures=[
            ("Service Visits", "SUM ( Technician[Visits] )", "#,0", "Pool service", ""),
            ("Repeat Visits", "SUM ( Technician[RepeatVisits] )", "#,0", "Pool service", "Second visits made because the first reading was out of range."),
            ("Repeat Rate", "DIVIDE ( [Repeat Visits], [Service Visits] )", "0.0%", "Pool service", ""),
            ("Technician Days", "SUM ( Technician[WorkingDays] )", "#,0", "Pool service", "Days a technician made at least one visit."),
            ("Visits Per Working Day", "DIVIDE ( [Service Visits], [Technician Days] )", "0.0", "Pool service", ""),
            ("Out Of Range Visits", "SUM ( Technician[OutOfRangeVisits] )", "#,0", "Pool service", "Visits where a chlorine, pH or alkalinity reading was outside its range."),
        ]),
]

RELATIONSHIPS = [
    ("guardcoverage_date", "GuardCoverage", "ShiftDate", "Date", "Date"), ("instructorcoverage_date", "InstructorCoverage", "SessionDate", "Date", "Date"),
    ("retention_date", "Retention", "TermStart", "Date", "Date"), ("revenue_date", "Revenue", "MonthStart", "Date", "Date"), ("technician_date", "Technician", "MonthStart", "Date", "Date"),
    ("guardcoverage_location", "GuardCoverage", "LocationId", "Location", "LocationId"), ("instructorcoverage_location", "InstructorCoverage", "LocationId", "Location", "LocationId"),
    ("retention_location", "Retention", "LocationId", "Location", "LocationId"), ("revenue_location", "Revenue", "LocationId", "Location", "LocationId"),
    ("certification_location", "Certification", "LocationId", "Location", "LocationId"),
]

DATE_TMDL = """table Date
	dataCategory: Time

	column Date
		dataType: dateTime
		isKey
		formatString: yyyy-mm-dd
		summarizeBy: none
		sourceColumn: [Date]

	column 'Year' = YEAR ( [Date] )
		dataType: int64
		formatString: 0
		summarizeBy: none

	column 'Month' = DATE ( YEAR ( [Date] ), MONTH ( [Date] ), 1 )
		dataType: dateTime
		formatString: mmm yyyy
		summarizeBy: none

	partition Date = calculated
		mode: import
		source = CALENDAR ( MIN ( GuardCoverage[ShiftDate] ), MAX ( GuardCoverage[ShiftDate] ) )
"""

EXPRESSIONS = '''/// Where the CSV files are. A folder path ending in a backslash, or the web address of the same folder (the default, the public repo). Change it in Home > Transform data > Edit parameters.
expression DataFolder = "https://raw.githubusercontent.com/Exalt24/api-analytics-hub/main/powerbi/aquatics/data/" meta [IsParameterQuery=true, IsParameterQueryRequired=true, Type="Text"]

/// Opens one CSV by name from DataFolder, from disk or from the web, so the same model works from a clone or from the public address.
expression GetFile =
\t\t\t(name as text) as binary =>
\t\t\tif Text.StartsWith(DataFolder, "http") then Web.Contents(DataFolder, [RelativePath = name]) else File.Contents(DataFolder & name)
'''


def table_tmdl(t: dict) -> str:
    out = [f"table {t['name']}", ""]
    for _src, name, kind, hidden in t["cols"]:
        dtype, extra, _m = KINDS[kind]
        out.append(f"\tcolumn {name}")
        out.append(f"\t\tdataType: {dtype}")
        for line in extra:
            out.append(f"\t\t{line}")
        if hidden:
            out.append("\t\tisHidden")
        out.append("\t\tsummarizeBy: none")
        out.append(f"\t\tsourceColumn: {name}")
        out.append("")
    for name, dax, fmt, folder, desc in t["measures"]:
        if desc:
            out.append(f"\t/// {desc}")
        out.append(f"\tmeasure '{name}' = {dax}")
        out.append(f"\t\tformatString: {fmt}")
        out.append(f"\t\tdisplayFolder: {folder}")
        out.append("")
    n = len(t["cols"])
    typed = ", ".join(f'{{"{src}", {KINDS[kind][2]}}}' for src, _n, kind, _h in t["cols"])
    renamed = ", ".join(f'{{"{src}", "{name}"}}' for src, name, _k, _h in t["cols"])
    out += [
        f"\tpartition {t['name']} = m",
        "\t\tmode: import",
        "\t\tsource =",
        "\t\t\t\tlet",
        f'\t\t\t\t    Source = Csv.Document(GetFile("{t["csv"]}"), [Delimiter = ",", Columns = {n}, Encoding = 65001, QuoteStyle = QuoteStyle.Csv]),',
        "\t\t\t\t    Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars = true]),",
        f'\t\t\t\t    Typed = Table.TransformColumnTypes(Promoted, {{{typed}}}, "en-US"),',
        f"\t\t\t\t    Renamed = Table.RenameColumns(Typed, {{{renamed}}})",
        "\t\t\t\tin",
        "\t\t\t\t\tRenamed",
        "",
    ]
    return "\n".join(out)


def model_files() -> dict[str, str]:
    names = ["Date"] + [t["name"] for t in TABLES]
    files = {
        "definition.pbism": '{\n  "version": "4.2",\n  "settings": {}\n}\n',
        "definition/database.tmdl": "database\n\tcompatibilityLevel: 1601\n",
        "definition/model.tmdl": "model Model\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n\tdiscourageImplicitMeasures\n\tsourceQueryCulture: en-US\n\n"
        + "".join(f"ref table {n}\n" for n in names) + "\nref expression DataFolder\nref expression GetFile\n",
        "definition/expressions.tmdl": EXPRESSIONS,
        "definition/relationships.tmdl": "\n".join(f"relationship {n}\n\tfromColumn: {ft}.{fc}\n\ttoColumn: {tt}.{tc}\n" for n, ft, fc, tt, tc in RELATIONSHIPS),
        "definition/tables/Date.tmdl": DATE_TMDL,
    }
    for t in TABLES:
        files[f"definition/tables/{t['name']}.tmdl"] = table_tmdl(t)
    return files


# ---------------------------------------------------------------------------- the report

MEASURE_TABLE = {m[0]: t["name"] for t in TABLES for m in t["measures"]}
COLUMN_TABLE = {(t["name"], c[1]) for t in TABLES for c in t["cols"]} | {("Date", "Date"), ("Date", "Month"), ("Date", "Year")}
SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/"


def ref(spec: str) -> tuple[str, dict]:
    """'Table.Column' for a column, or a measure's name. Returns the query reference and the field."""
    if spec in MEASURE_TABLE:
        ent = MEASURE_TABLE[spec]
        return f"{ent}.{spec}", {"Measure": {"Expression": {"SourceRef": {"Entity": ent}}, "Property": spec}}
    ent, prop = spec.split(".", 1)
    assert (ent, prop) in COLUMN_TABLE, spec
    return spec, {"Column": {"Expression": {"SourceRef": {"Entity": ent}}, "Property": prop}}


def projection(spec: str) -> dict:
    qref, field = ref(spec)
    return {"field": field, "queryRef": qref, "nativeQueryRef": qref.split(".", 1)[1]}


def literal(value: str) -> dict:
    return {"expr": {"Literal": {"Value": value}}}


def container(name: str, n: int, x: int, y: int, w: int, h: int, visual: dict) -> dict:
    return {"$schema": SCHEMA + "visualContainer/2.0.0/schema.json", "name": name, "position": {"x": x, "y": y, "z": n, "height": h, "width": w, "tabOrder": n}, "visual": visual}


def title_box(text: str) -> dict:
    return {"visualType": "textbox", "objects": {"general": [{"properties": {"paragraphs": [{"textRuns": [{"value": text, "textStyle": {"fontSize": "20pt", "fontWeight": "bold"}}]}]}}]}, "drillFilterOtherVisuals": True}


def card(measure: str) -> dict:
    return {"visualType": "card", "query": {"queryState": {"Values": {"projections": [projection(measure)]}}},
            "objects": {"labels": [{"properties": {"fontSize": literal("36D")}}], "categoryLabels": [{"properties": {"fontSize": literal("12D")}}]}, "drillFilterOtherVisuals": True}


def titled(visual: dict, title: str) -> dict:
    visual["visualContainerObjects"] = {"title": [{"properties": {"show": literal("true"), "text": literal(f"'{title}'")}}]}
    visual["drillFilterOtherVisuals"] = True
    return visual


def chart(kind: str, title: str, category: str, values: list[str], series: str | None = None) -> dict:
    state = {"Category": {"projections": [projection(category)]}, "Y": {"projections": [projection(v) for v in values]}}
    if series:
        state["Series"] = {"projections": [projection(series)]}
    return titled({"visualType": kind, "query": {"queryState": state}}, title)


def table(title: str, specs: list[str]) -> dict:
    return titled({"visualType": "tableEx", "query": {"queryState": {"Values": {"projections": [projection(s) for s in specs]}}}}, title)


PAGES = [
    ("leadership", "Leadership", "Aquatics: revenue, enrolment and retention (sample data)", [
        ("card", "Invoiced", (20, 70, 240, 95)), ("card", "Open Balance", (270, 70, 240, 95)), ("card", "Retention Rate", (520, 70, 240, 95)),
        ("card", "Guard Coverage", (770, 70, 240, 95)), ("card", "Expiring In 30 Days", (1020, 70, 240, 95)),
        ("chart", ("columnChart", "Revenue by month and line of business", "Date.Month", ["Invoiced"], "Revenue.Line"), (20, 175, 620, 265)),
        ("chart", ("clusteredColumnChart", "Retention and fill rate by level", "Retention.Level", ["Retention Rate", "Fill Rate"], None), (650, 175, 610, 265)),
        ("table", ("Enrolment and retention by location and level", ["Location.LocationName", "Retention.Level", "Children Enrolled", "Children Waitlisted", "Fill Rate", "Retention Rate"]), (20, 450, 1240, 260)),
    ]),
    ("staffing", "Staffing and service", "Aquatics: coverage, certifications and service visits (sample data)", [
        ("card", "Guard Coverage", (20, 70, 240, 95)), ("card", "Gap Days", (270, 70, 240, 95)), ("card", "No Shows", (520, 70, 240, 95)),
        ("card", "Unfilled Shifts", (770, 70, 240, 95)), ("card", "Visits Per Working Day", (1020, 70, 240, 95)),
        ("chart", ("clusteredColumnChart", "Guard gap days and hours by location", "Location.LocationName", ["Gap Days", "Hours Gap"], None), (20, 175, 420, 265)),
        ("chart", ("lineChart", "Lessons cancelled for no instructor by month", "Date.Month", ["Sessions Cancelled No Instructor"], None), (450, 175, 400, 265)),
        ("chart", ("clusteredColumnChart", "Visits per working day by technician", "Technician.TechnicianId", ["Visits Per Working Day"], None), (860, 175, 400, 265)),
        ("table", ("Certifications to renew (expired or within 30 days)", ["Certification.StaffId", "Certification.CertType", "Certification.ExpiresOn", "Certification.DaysToExpiry", "Needs Renewal Flag"]), (20, 450, 620, 260)),
        ("table", ("Service visits per technician", ["Technician.TechnicianId", "Service Visits", "Repeat Rate", "Visits Per Working Day", "Out Of Range Visits"]), (650, 450, 610, 260)),
    ]),
]


def report_files() -> dict[str, str]:
    j = lambda d: json.dumps(d, indent=2) + "\n"  # noqa: E731
    files = {
        "definition.pbir": j({"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json", "version": "4.0",
                              "datasetReference": {"byPath": {"path": "../AquaticsHub.SemanticModel"}}}),
        "definition/report.json": j({"$schema": SCHEMA + "report/3.0.0/schema.json", "themeCollection": {"baseTheme": {"name": "CY24SU10", "reportVersionAtImport": {"visual": "2.0.0", "report": "3.0.0", "page": "2.0.0"}, "type": "SharedResources"}},
                                     "settings": {"useStylableVisualContainerHeader": True, "exportDataMode": "AllowSummarized", "defaultDrillFilterOtherVisuals": True}}),
        "definition/version.json": j({"$schema": SCHEMA + "versionMetadata/1.0.0/schema.json", "version": "2.0.0"}),
        "definition/pages/pages.json": j({"$schema": SCHEMA + "pagesMetadata/1.0.0/schema.json", "pageOrder": [p[0] for p in PAGES], "activePageName": PAGES[0][0]}),
    }
    for key, display, heading, items in PAGES:
        files[f"definition/pages/{key}/page.json"] = j({"$schema": SCHEMA + "page/2.0.0/schema.json", "name": key, "displayName": display, "displayOption": "FitToPage", "height": 720, "width": 1280})
        n = 1
        files_for = [("title", heading, (20, 10, 900, 50))] + items
        for entry in files_for:
            kind, payload, (x, y, w, h) = entry
            vname = f"v{n:02d}{key[:5]}".ljust(20, "0")
            if kind == "title":
                visual = title_box(payload)
            elif kind == "card":
                visual = card(payload)
            elif kind == "chart":
                visual = chart(*payload)
            else:
                visual = table(*payload)
            files[f"definition/pages/{key}/visuals/{vname}/visual.json"] = j(container(vname, n, x, y, w, h, visual))
            n += 1
    return files


def project_files() -> dict[Path, str]:
    out: dict[Path, str] = {HERE / "AquaticsHub.pbip": json.dumps({"$schema": "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json", "version": "1.0",
                                                                    "artifacts": [{"report": {"path": "AquaticsHub.Report"}}], "settings": {"enableAutoRecovery": True}}, indent=2) + "\n"}
    for rel, text in model_files().items():
        out[MODEL / rel] = text
    for rel, text in report_files().items():
        out[REPORT / rel] = text
    return out


# ---------------------------------------------------------------------------- the data

def cell(v, kind: str) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(int(v)) if kind == "int" else str(v)


def export(company: str, dsn: str | None = None) -> dict[str, str]:
    sys.path.insert(0, str(ROOT / "analytics-engineering" / "aquatics"))
    import pgdb
    import tenant_access

    schema, role = tenant_access.names(company)
    conn = pgdb.connect(dsn)
    out = {}
    try:
        with conn.cursor() as cur:
            cur.execute(f"set role {pgdb.quote_ident(role)}")  # what the company's own reader can see, nothing more
            for t in TABLES:
                cols = ", ".join(c[0] for c in t["cols"])
                cur.execute(f"select {cols} from {pgdb.quote_ident(schema)}.{pgdb.quote_ident(t['mart'])} order by {', '.join(str(i + 1) for i in range(len(t['cols'])))}")
                buf = io.StringIO(newline="")
                w = csv.writer(buf, lineterminator="\n")
                w.writerow([c[0] for c in t["cols"]])
                for row in cur.fetchall():
                    w.writerow([cell(v, c[2]) for v, c in zip(row, t["cols"])])
                out[t["csv"]] = buf.getvalue()
    finally:
        conn.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--export", metavar="COMPANY", help="write the CSV files from that company's reader views (needs the warehouse)")
    ap.add_argument("--check", action="store_true", help="compare the model and report files on disk with what this script writes")
    ap.add_argument("--dsn")
    args = ap.parse_args()
    if args.export:
        DATA.mkdir(exist_ok=True)
        for name, text in export(args.export, args.dsn).items():
            (DATA / name).write_bytes(text.encode("utf-8"))
            print(f"wrote {name}: {text.count(chr(10)) - 1} rows")
        return 0
    files = project_files()
    if args.check:
        bad = [str(p.relative_to(HERE)) for p, text in files.items() if not p.exists() or p.read_bytes() != text.encode("utf-8")]
        print("project files match the tables in this script" if not bad else "differs: " + ", ".join(bad))
        return 1 if bad else 0
    for p, text in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    print(f"wrote {len(files)} files under {HERE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
