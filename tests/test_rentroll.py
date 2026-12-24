from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

import pytest

from app.rentroll.reconcile import Unreadable, main, money, read_export, read_master, reconcile

SAMPLES = Path(__file__).resolve().parents[1] / "examples" / "rentroll"
EXPORT_HEAD = "Unit,BD/BA,Tenant,Status,Rent,Lease To,Past Due"
MASTER_HEAD = "Property,Unit,Status,Tenant,Rent,Lease End"


def _file(tmp_path: Path, name: str, *lines: str) -> Path:
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _run(tmp_path: Path, export_rows: list[str], master_rows: list[str], **kwargs) -> list[tuple[str, str, str]]:
    export = _file(tmp_path, "e.csv", "Rent Roll", "As of: 12/01/2026", "", EXPORT_HEAD, "Elm,,,,,,", *export_rows)
    master = _file(tmp_path, "m.csv", MASTER_HEAD, *master_rows)
    return [(i.kind, i.unit, i.field) for i in reconcile(read_export(export), read_master(master), **kwargs)]


def test_the_sample_files_give_exactly_this_list():
    items = reconcile(read_export(SAMPLES / "appfolio_rent_roll_sample.csv"), read_master(SAMPLES / "master_rent_roll_sample.csv"))
    assert [(i.kind, i.unit, i.field, i.master, i.appfolio) for i in items] == [
        ("late balance", "2", "past due", "", "610.00"),
        ("mismatch", "2", "rent", "1500", "1525.00"),
        ("new vacancy", "3", "status", "Occupied", "vacant-unrented"),
        ("mismatch", "3", "tenant", "Dev Patel", ""),
        ("new vacancy", "4", "status", "Occupied", "notice-unrented"),
        ("mismatch", "6", "unit", "not in sheet", "listed"),
        ("mismatch", "7", "unit", "listed", "not in export"),
    ]


def test_matching_files_give_an_empty_list(tmp_path):
    assert _run(tmp_path, ['1,1/1,"Doe, Jane",Current,"$1,000.00",12/31/2026,0.00'],
                ["Elm,1,occupied,Jane Doe,1000,2026-12-31"]) == []


@pytest.mark.parametrize("status,sheet,expected", [
    ("Vacant-Unrented", "Occupied", [("new vacancy", "1", "status")]),
    ("Vacant-Unrented", "Vacant", []),
    ("Vacant-Unrented", "Leased", [("new vacancy", "1", "status")]),
    ("Notice-Unrented", "Notice", []),
    ("Notice-Unrented", "Occupied", [("new vacancy", "1", "status")]),
    ("Notice-Rented", "Occupied", [("mismatch", "1", "status")]),
    ("Vacant-Rented", "Occupied", [("mismatch", "1", "status")]),
    ("Evict", "Occupied", []),
])
def test_each_status(tmp_path, status, sheet, expected):
    assert _run(tmp_path, ["1,1/1,,%s,,,0" % status], ["Elm,1,%s,,," % sheet]) == expected


def test_a_vacant_unit_missing_from_the_sheet_is_a_new_vacancy_once(tmp_path):
    assert _run(tmp_path, ["1,1/1,,Vacant-Unrented,,,0"], ["Elm,2,Vacant,,,"]) == [
        ("new vacancy", "1", "status"), ("mismatch", "2", "unit")]


@pytest.mark.parametrize("past_due,floor,listed", [("0.00", "0", False), ("(40.00)", "0", False), ("", "0", False),
                                                    ("0.01", "0", True), ("49.99", "50", False), ("50.00", "50", True)])
def test_late_balance_threshold(tmp_path, past_due, floor, listed):
    got = _run(tmp_path, ["1,1/1,A,Current,10,,%s" % past_due], ["Elm,1,Occupied,A,10,"], min_past_due=Decimal(floor))
    assert got == ([("late balance", "1", "past due")] if listed else [])


def test_an_occupied_unit_with_no_rent_in_the_export_is_reported(tmp_path):
    assert _run(tmp_path, ["1,1/1,A,Current,,,0"], ["Elm,1,Occupied,A,900,"]) == [("mismatch", "1", "rent")]


def test_lease_end_difference(tmp_path):
    assert _run(tmp_path, ["1,1/1,A,Current,10,06/30/2027,0"], ["Elm,1,Occupied,A,10,05/31/2027"]) == [("mismatch", "1", "lease end")]


def test_the_same_unit_number_in_two_properties_stays_two_units(tmp_path):
    assert _run(tmp_path, ["1,1/1,A,Current,10,,0", "1 Units,,,,,,", "Oak,,,,,,", "1,1/1,B,Current,20,,0", "1 Units,,,,,,", "Total 2 Units,,,,,,"],
                ["Elm,1,Occupied,A,10,", "Oak,1,Occupied,B,20,"]) == []


def test_a_banner_can_be_matched_by_either_part(tmp_path):
    export = _file(tmp_path, "e.csv", EXPORT_HEAD, "12 Elm St - Elm,,,,,,", "1,1/1,A,Current,10,,0")
    for spelling in ("Elm", "12 Elm St", "12 elm st -  Elm"):
        master = _file(tmp_path, "m.csv", MASTER_HEAD, "%s,1,Occupied,A,10," % spelling)
        assert reconcile(read_export(export), read_master(master)) == []


def test_a_name_that_fits_two_properties_is_refused(tmp_path):
    export = _file(tmp_path, "e.csv", EXPORT_HEAD, "1 A St - Elm,,,,,,", "1,1/1,A,Current,10,,0", "2 B St - Elm,,,,,,", "2,1/1,B,Current,10,,0")
    master = _file(tmp_path, "m.csv", MASTER_HEAD, "Elm,1,Occupied,A,10,")
    with pytest.raises(Unreadable, match="more than one property"):
        reconcile(read_export(export), read_master(master))


def test_a_property_column_works_without_banners(tmp_path):
    export = _file(tmp_path, "e.csv", "Property,Unit,Tenant,Status,Rent,Past Due", "Elm,1,A,Current,10,0")
    assert list(read_export(export)) == [("elm", "1")]


@pytest.mark.parametrize("lines,message", [
    (["Unit,Tenant,Status,Rent", "Elm,,,", "1,A,Current,10"], "past due"),
    (["Unit,Tenant,Status,Rent,Rent,Past Due", "1,A,Current,1,2,0"], "twice"),
    (["Tenant,Rent", "A,10"], "header row"),
    ([EXPORT_HEAD, "1,1/1,A,Current,10,,0"], "no property"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,,0", "1,1/1,B,Current,10,,0"], "twice"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Occupied-ish,10,,0"], "unknown unit status"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,ten,,0"], "not an amount"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,,NaN"], "not an amount"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,31/12/2026,0"], "not a date"),
    ([EXPORT_HEAD, "Elm,,,,,,", ",1/1,A,Current,10,,0"], "no unit"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,,0", "2 Units,,,,,,"], "says 2 units"),
    ([EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,,0", "Total 3 Units,,,,,,"], "footer says 3"),
    ([EXPORT_HEAD, "Elm,,,,,,"], "no units"),
])
def test_an_unreadable_export_is_refused(tmp_path, lines, message):
    with pytest.raises(Unreadable, match=message):
        read_export(_file(tmp_path, "e.csv", *lines))


@pytest.mark.parametrize("lines,message", [
    ([MASTER_HEAD, "Elm,1,Empty,,,"], "not Occupied"),
    ([MASTER_HEAD, ",1,Vacant,,,"], "no property or unit"),
    ([MASTER_HEAD, "Elm,1,Vacant,,,", "elm,1,Vacant,,,"], "twice"),
    ([MASTER_HEAD], "no units"),
    (["Unit,Status", "1,Vacant"], "missing the column"),
])
def test_an_unreadable_master_is_refused(tmp_path, lines, message):
    with pytest.raises(Unreadable, match=message):
        read_master(_file(tmp_path, "m.csv", *lines))


def test_money_formats():
    assert money("$1,234.50", "x") == Decimal("1234.50")
    assert money("(40.00)", "x") == Decimal("-40.00")
    assert money("  ", "x") is None


def test_the_command_writes_a_review_list_and_leaves_both_inputs_alone(tmp_path):
    export = _file(tmp_path, "e.csv", EXPORT_HEAD, "Elm,,,,,,", '1,1/1,"=HYPERLINK(""x"")",Current,10,,5')
    master = _file(tmp_path, "m.csv", MASTER_HEAD, "Elm,1,Occupied,A,10,")
    before = export.read_bytes(), master.read_bytes()
    out = tmp_path / "review.csv"
    assert main(["--export", str(export), "--master", str(master), "--out", str(out)]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["kind"] for r in rows] == ["late balance", "mismatch"]
    assert rows[1]["appfolio"].startswith("'=")
    assert all(r["approve"] == "" for r in rows)
    assert (export.read_bytes(), master.read_bytes()) == before


def test_the_command_writes_nothing_when_it_cannot_read(tmp_path, capsys):
    export = _file(tmp_path, "e.csv", EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Mystery,10,,0")
    master = _file(tmp_path, "m.csv", MASTER_HEAD, "Elm,1,Occupied,A,10,")
    out = tmp_path / "review.csv"
    assert main(["--export", str(export), "--master", str(master), "--out", str(out)]) == 2
    assert not out.exists() and "nothing written" in capsys.readouterr().err


def test_the_command_refuses_to_overwrite_an_input(tmp_path):
    export = _file(tmp_path, "e.csv", EXPORT_HEAD, "Elm,,,,,,", "1,1/1,A,Current,10,,0")
    master = _file(tmp_path, "m.csv", MASTER_HEAD, "Elm,1,Occupied,A,10,")
    before = master.read_bytes()
    assert main(["--export", str(export), "--master", str(master), "--out", str(master)]) == 2
    assert master.read_bytes() == before
