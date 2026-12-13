"""The aquatics Power BI project (powerbi/aquatics), checked without Power BI Desktop, and the figures in its CSV files tied back to the generator.

    python -m pytest analytics-engineering/aquatics/test_powerbi_aquatics.py -q

What is checked: every column the model names is in its CSV file, every relationship joins real columns, every measure refers only to columns and measures that exist, every field
a visual uses exists, no visual sits off the page, and the CSV figures (revenue by line and month, hours worked, certifications by status, service visits, classes and places)
equal what the generator produced. The files have not been opened in Power BI Desktop; what Desktop would add is that the DAX returns these numbers, which is not claimed here.
`problems()` is run on the real project (it must find nothing) and on copies broken one way at a time (it must find each break), so a check that could never fail is caught.
One test also re-exports the CSV files from the warehouse and compares them byte for byte; it skips when the warehouse is not running.
"""
from __future__ import annotations

import csv
import json
import re
import shutil
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest

import generate_aquatics as gen
import pgdb

HERE = Path(__file__).resolve().parent
PBI = HERE.parents[1] / "powerbi" / "aquatics"
EXPORT_COMPANY = "harbor"


def read(path: Path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def tmdl_tables(root: Path) -> dict[str, dict]:
    """Each model table: its columns (name), its measures (name -> DAX), its csv and the source and renamed columns of its Power Query steps."""
    out = {}
    for p in sorted((root / "AquaticsHub.SemanticModel" / "definition" / "tables").glob("*.tmdl")):
        text = p.read_text(encoding="utf-8")
        entry = {"columns": [m.group(1).strip("'") for m in re.finditer(r"^\tcolumn ('[^']+'|\w+)", text, re.M)],
                 "measures": {m.group(1): m.group(2) for m in re.finditer(r"^\tmeasure '([^']+)' = (.*)$", text, re.M)}}
        csvname = re.search(r'GetFile\("([^"]+)"\)', text)
        entry["csv"] = csvname.group(1) if csvname else None
        typed = re.search(r'Typed = Table\.TransformColumnTypes\(Promoted, \{(.*?)\}, "en-US"\)', text)
        entry["typed"] = re.findall(r'\{"(\w+)", ', typed.group(1)) if typed else []
        ren = re.search(r"Renamed = Table\.RenameColumns\(.*\)", text)
        entry["renamed"] = dict(re.findall(r'\{"(\w+)", "(\w+)"\}', ren.group(0))) if ren else {}
        out[p.stem] = entry
    return out


def visual_fields(node):
    if isinstance(node, dict):
        for kind in ("Measure", "Column"):
            if kind in node and "Property" in node[kind]:
                yield kind, node[kind]["Expression"]["SourceRef"]["Entity"], node[kind]["Property"]
        for v in node.values():
            yield from visual_fields(v)
    elif isinstance(node, list):
        for v in node:
            yield from visual_fields(v)


def problems(root: Path) -> list[str]:
    """Every way the project is not consistent with itself, as plain sentences. Empty means consistent."""
    out: list[str] = []
    model = root / "AquaticsHub.SemanticModel" / "definition"
    tables = tmdl_tables(root)
    listed = set(re.findall(r"^ref table (\w+)", (model / "model.tmdl").read_text(encoding="utf-8"), re.M))
    if listed != set(tables):
        out.append(f"the model lists {sorted(listed)} but the table files are {sorted(tables)}")
    all_measures = {m: t for t, e in tables.items() for m in e["measures"]}
    for name, e in tables.items():
        if e["csv"]:
            header = list(read(root / "data" / e["csv"])[0].keys()) if (root / "data" / e["csv"]).exists() and read(root / "data" / e["csv"]) else None
            if header is None:
                out.append(f"{name}: {e['csv']} is missing or empty")
            elif e["typed"] != header:
                out.append(f"{name}: the Power Query step names {e['typed']} but {e['csv']} has {header}")
            if set(e["renamed"].values()) != set(e["columns"]):
                out.append(f"{name}: the renamed columns do not match the model's columns")
        for m, dax in e["measures"].items():
            for col_table, col in re.findall(r"\b(\w+)\[(\w+)\]", dax):
                if col not in tables.get(col_table, {"columns": []})["columns"]:
                    out.append(f"measure {m}: {col_table}[{col}] does not exist")
            for ref in re.findall(r"(?<![\w'])\[([^\]]+)\]", dax):
                if ref not in all_measures and ref not in e["columns"]:
                    out.append(f"measure {m}: [{ref}] is not a measure")
    rels = re.findall(r"relationship (\w+)\n\tfromColumn: (\w+)\.(\w+)\n\ttoColumn: (\w+)\.(\w+)", (model / "relationships.tmdl").read_text(encoding="utf-8"))
    for n, ft, fc, tt, tc in rels:
        if fc not in tables.get(ft, {"columns": []})["columns"] or tc not in tables.get(tt, {"columns": []})["columns"]:
            out.append(f"relationship {n} joins a column that does not exist")
    pages = json.loads((root / "AquaticsHub.Report" / "definition" / "pages" / "pages.json").read_text(encoding="utf-8"))
    for page in pages["pageOrder"]:
        if not (root / "AquaticsHub.Report" / "definition" / "pages" / page / "page.json").exists():
            out.append(f"page {page} has no file")
    for p in sorted((root / "AquaticsHub.Report" / "definition" / "pages").glob("*/visuals/*/visual.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        pos = doc["position"]
        if pos["x"] < 0 or pos["y"] < 0 or pos["x"] + pos["width"] > 1280 or pos["y"] + pos["height"] > 720:
            out.append(f"{doc['name']} sits off the page")
        for kind, entity, prop in visual_fields(doc):
            if kind == "Measure" and prop not in tables.get(entity, {"measures": {}})["measures"]:
                out.append(f"{doc['name']}: measure {entity}.{prop} does not exist")
            if kind == "Column" and prop not in tables.get(entity, {"columns": []})["columns"]:
                out.append(f"{doc['name']}: column {entity}.{prop} does not exist")
    pbip = json.loads((root / "AquaticsHub.pbip").read_text(encoding="utf-8"))
    pbir = json.loads((root / "AquaticsHub.Report" / "definition.pbir").read_text(encoding="utf-8"))
    if not (root / pbip["artifacts"][0]["report"]["path"] / "definition.pbir").exists():
        out.append("the project file does not point at the report")
    if not (root / "AquaticsHub.Report" / pbir["datasetReference"]["byPath"]["path"] / "definition.pbism").exists():
        out.append("the report does not point at the model")
    return out


def tie_out(data: Path, rows: dict[str, list[list]], as_of: date) -> list[str]:
    """The CSV figures against the generator's own rows."""
    out: list[str] = []
    cols = lambda t: [c for c, _ in gen.RAW_TABLES[t]]  # noqa: E731
    rec = lambda t: [dict(zip(cols(t), r)) for r in rows[t]]  # noqa: E731

    want = defaultdict(int)
    for i in rec("invoices"):
        if i["invoice_status"] != "void":
            want[(i["line"], i["invoice_date"].strftime("%Y-%m-01"))] += i["amount_cents"]
    got = defaultdict(int)
    for r in read(data / "fct_revenue_monthly.csv"):
        got[(r["line"], r["month_start"])] += int(r["invoiced_cents"])
    if dict(want) != dict(got):
        out.append("revenue by line and month differs from the invoices")

    worked = sum((s["end_hour"] - s["start_hour"]) for s in rec("shifts") if s["shift_status"] == "worked")
    required = sum((s["end_hour"] - s["start_hour"]) for s in rec("shifts"))
    cov = read(data / "fct_guard_coverage_daily.csv")
    if sum(float(r["hours_worked"]) for r in cov) != worked or sum(float(r["hours_required"]) for r in cov) != required:
        out.append("guard hours differ from the shifts")
    if sum(int(r["slots_no_show"]) for r in cov) != sum(1 for s in rec("shifts") if s["shift_status"] == "no_show"):
        out.append("no shows differ from the shifts")

    status = Counter()
    for c in rec("certifications"):
        left = (c["expires_on"] - as_of).days
        status["expired" if left < 0 else "expires_in_30_days" if left <= 30 else "expires_in_31_to_90_days" if left <= 90 else "valid"] += 1
    if Counter(r["cert_status"] for r in read(data / "fct_certifications.csv")) != status:
        out.append("certifications by status differ from the certification dates")

    if sum(int(r["visits"]) for r in read(data / "fct_technician_monthly.csv")) != len(rows["service_visits"]):
        out.append("technician visits differ from the visits")
    ret = read(data / "fct_enrolment_retention.csv")
    if sum(int(r["classes"]) for r in ret) != len(rows["classes"]) or sum(int(r["capacity"]) for r in ret) != sum(c["capacity"] for c in rec("classes")):
        out.append("classes or places differ from the classes")
    sessions = Counter(s["session_status"] for s in rec("class_sessions"))
    inst = read(data / "fct_instructor_coverage_daily.csv")
    if sum(int(r["sessions_cancelled_no_instructor"]) for r in inst) != sessions["cancelled_no_instructor"] or sum(int(r["sessions_held"]) for r in inst) != sessions["held"]:
        out.append("instructor sessions differ from the class sessions")
    return out


@pytest.fixture(scope="module")
def harbor():
    cfg = gen.load_config(gen.COMPANIES / f"{EXPORT_COMPANY}.json")
    return cfg, gen.build(cfg)


# ------------------------------------------------------------------ positive control


def test_the_real_project_is_consistent_with_itself():
    assert problems(PBI) == []


def test_the_csv_figures_equal_what_the_generator_produced(harbor):
    cfg, rows = harbor
    assert tie_out(PBI / "data", rows, date.fromisoformat(cfg["as_of"])) == []


def test_the_project_has_two_pages_ten_relationships_and_every_table_of_the_brief():
    tables = tmdl_tables(PBI)
    assert set(tables) == {"Date", "Location", "Retention", "GuardCoverage", "InstructorCoverage", "Certification", "Revenue", "Technician"}
    assert sum(len(e["measures"]) for e in tables.values()) == 33
    pages = json.loads((PBI / "AquaticsHub.Report" / "definition" / "pages" / "pages.json").read_text(encoding="utf-8"))
    assert pages["pageOrder"] == ["leadership", "staffing"]
    assert len(list((PBI / "AquaticsHub.Report" / "definition" / "pages").glob("*/visuals/*/visual.json"))) == 9 + 11
    assert len(re.findall(r"^relationship ", (PBI / "AquaticsHub.SemanticModel" / "definition" / "relationships.tmdl").read_text(encoding="utf-8"), re.M)) == 10


def test_the_files_are_what_build_project_writes():
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_project", PBI / "build_project.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bad = [str(p) for p, text in mod.project_files().items() if not p.exists() or p.read_bytes() != text.encode("utf-8")]
    assert bad == [], "run powerbi/aquatics/build_project.py again"


def test_there_is_no_company_id_and_no_child_name_in_any_csv_file():
    for p in (PBI / "data").glob("*.csv"):
        header = p.read_text(encoding="utf-8").splitlines()[0].split(",")
        assert not {"company_id", "first_name", "child_id", "birth_year", "parent_customer_id"} & set(header), p.name


# ------------------------------------------------------------------ each break is found


def broken_copy(tmp_path: Path, edit) -> Path:
    root = tmp_path / "aquatics"
    shutil.copytree(PBI, root)
    edit(root)
    return root


def sub(path: str, old: str, new: str):
    def edit(root: Path):
        p = root / path
        text = p.read_text(encoding="utf-8")
        assert old in text, (path, old)
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
    return edit


MODEL_DIR = "AquaticsHub.SemanticModel/definition/"
VISUAL = "AquaticsHub.Report/definition/pages/leadership/visuals/v02leade000000000000/visual.json"


@pytest.mark.parametrize("label,edit", [
    ("a measure names a column that does not exist", sub(MODEL_DIR + "tables/Revenue.tmdl", "SUM ( Revenue[PaidCents] )", "SUM ( Revenue[PaidDollars] )")),
    ("a measure names a measure that does not exist", sub(MODEL_DIR + "tables/GuardCoverage.tmdl", "DIVIDE ( [Hours Worked], [Hours Required] )", "DIVIDE ( [Hours Worked], [Hours Needed] )")),
    ("a relationship joins a missing column", sub(MODEL_DIR + "relationships.tmdl", "toColumn: Location.LocationId", "toColumn: Location.Id")),
    ("a table file is not listed in the model", sub(MODEL_DIR + "model.tmdl", "ref table Revenue\n", "")),
    ("a visual uses a missing measure", sub(VISUAL, '"Property": "Invoiced"', '"Property": "Invoiced Total"')),
    ("a visual sits off the page", sub(VISUAL, '"x": 20,', '"x": 1200,')),
    ("a csv column is renamed", sub("data/fct_revenue_monthly.csv", "invoiced_cents", "invoiced_dollars")),
    ("the project file points nowhere", sub("AquaticsHub.pbip", "AquaticsHub.Report", "Missing.Report")),
    ("a page has no file", sub("AquaticsHub.Report/definition/pages/pages.json", '"staffing"', '"nopage"')),
])
def test_a_broken_project_is_found(tmp_path, label, edit):
    assert problems(broken_copy(tmp_path, edit)), label + " went unnoticed"


def tamper_csv(name: str, column: str, delta: int):
    def edit(root: Path):
        p = root / "data" / name
        rows = read(p)
        rows[0][column] = str(int(float(rows[0][column])) + delta)
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
    return edit


@pytest.mark.parametrize("name,column", [
    ("fct_revenue_monthly.csv", "invoiced_cents"), ("fct_guard_coverage_daily.csv", "hours_worked"), ("fct_guard_coverage_daily.csv", "slots_no_show"),
    ("fct_technician_monthly.csv", "visits"), ("fct_enrolment_retention.csv", "capacity"), ("fct_instructor_coverage_daily.csv", "sessions_held"),
])
def test_a_figure_changed_by_one_in_a_csv_file_is_found(tmp_path, harbor, name, column):
    cfg, rows = harbor
    root = broken_copy(tmp_path, tamper_csv(name, column, 1))
    assert tie_out(root / "data", rows, date.fromisoformat(cfg["as_of"])), f"{name} {column} went unnoticed"


def test_a_certification_moved_across_the_30_day_line_is_found(tmp_path, harbor):
    cfg, rows = harbor

    def edit(root: Path):
        p = root / "data" / "fct_certifications.csv"
        data = read(p)
        row = next(r for r in data if r["cert_status"] == "expires_in_30_days")
        row["cert_status"] = "valid"
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(data[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(data)
    root = broken_copy(tmp_path, edit)
    assert tie_out(root / "data", rows, date.fromisoformat(cfg["as_of"]))


# ------------------------------------------------------------------ the warehouse


def test_exporting_again_from_the_warehouse_gives_the_same_bytes():
    try:
        conn = pgdb.connect()
    except Exception:
        pytest.skip("the warehouse is not running (analytics-engineering/README.md)")
    with conn.cursor() as cur:
        cur.execute("select count(*) from information_schema.tables where table_schema = 'aq_t_harbor'")
        loaded = cur.fetchone()[0]
    conn.close()
    if not loaded:
        pytest.skip("company harbor is not onboarded in the warehouse yet (onboard.py)")
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_project", PBI / "build_project.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fresh = mod.export(EXPORT_COMPANY)
    for name, text in fresh.items():
        assert (PBI / "data" / name).read_bytes() == text.encode("utf-8"), name + " differs; run build_project.py --export harbor"
    assert {p.name for p in (PBI / "data").glob("*.csv")} == set(fresh)


def test_the_history_the_report_covers_runs_to_the_as_of_day(harbor):
    cfg, _ = harbor
    days = sorted({r["shift_date"] for r in read(PBI / "data" / "fct_guard_coverage_daily.csv")})
    assert days[0] == cfg["history_start"] and days[-1] == cfg["as_of"]
    assert (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])) == timedelta(days=364)



