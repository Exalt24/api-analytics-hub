"""Checks an AppFolio rent roll export against a master rent roll sheet and writes a review list. It changes neither file.

AppFolio's own report help needs an account, so the export layout here is taken from public descriptions of real exports: a short preamble
(`Rent Roll`, `Exported On:` ...), a header row, an optional banner row naming each property, one row per unit, and `N Units` footer rows. Columns are
configurable in AppFolio, so they are found by name, never by position, and a missing one is refused. It has been run on the sample files in
`examples/rentroll/`, not on an export from a live AppFolio account, and it does not call AppFolio.

    python -m app.rentroll.reconcile --export appfolio.csv --master master.csv --out review.csv [--min-past-due 50]

THE MASTER SHEET is a CSV download of a Google Sheet tab with `Property`, `Unit`, `Status` (Occupied, Notice, Vacant or Leased), `Tenant`, `Rent`
and optionally `Lease End`.

THE REVIEW LIST has one row per item, with an empty `approve` column for a person to fill in:
  new vacancy      the export shows the unit vacant or on notice without a new lease, and the sheet does not yet
  mismatch         status, tenant, rent or lease end differ, or a unit is in only one of the two files
  late balance     `Past Due` above the minimum

It stops, writing nothing, on anything it cannot read for certain: a missing column, a unit listed twice, an unknown status, an unreadable amount or
date, or a unit count that disagrees with the export's own footer.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

#: AppFolio unit status to the status the master sheet uses.
STATUS_MAP = {
    "current": "Occupied", "evict": "Occupied", "notice-unrented": "Notice", "notice-rented": "Notice",
    "vacant-unrented": "Vacant", "vacant-rented": "Leased",
}
MASTER_STATUSES = {"occupied": "Occupied", "notice": "Notice", "vacant": "Vacant", "leased": "Leased"}
#: These have no new lease signed, so the unit needs a listing.
NEEDS_LISTING = frozenset({"vacant-unrented", "notice-unrented"})

EXPORT_REQUIRED = ("unit", "status", "tenant", "rent", "past due")
MASTER_REQUIRED = ("property", "unit", "status", "tenant", "rent")
REVIEW_HEADER = ("kind", "property", "unit", "field", "master sheet", "appfolio", "approve")

_FOOTER_RE = re.compile(r"(total\s+)?(\d+)\s+units?", re.I)


class Unreadable(ValueError):
    """The input cannot be read for certain, so no review list is written."""


@dataclass(frozen=True)
class Unit:
    property: str
    unit: str
    status: str
    tenant: str
    rent: Decimal | None
    lease_end: date | None
    past_due: Decimal = Decimal("0")
    source_status: str = ""


@dataclass(frozen=True)
class Item:
    kind: str
    property: str
    unit: str
    field: str
    master: str
    appfolio: str


def money(text: str, where: str) -> Decimal | None:
    """'$1,250.00' to Decimal; '(40.00)' is a credit; blank is None."""
    raw = text.strip().replace("$", "").replace(",", "")
    if not raw:
        return None
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1]
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise Unreadable("%s: %r is not an amount" % (where, text)) from None
    if not value.is_finite():
        raise Unreadable("%s: %r is not an amount" % (where, text))
    return value


def day(text: str, where: str) -> date | None:
    raw = text.strip()
    if not raw:
        return None
    for pattern in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, pattern).date()
        except ValueError:
            pass
    raise Unreadable("%s: %r is not a date (MM/DD/YYYY or YYYY-MM-DD)" % (where, text))


def _rows(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return [[cell.strip() for cell in row] for row in csv.reader(handle)]


def _header(rows: list[list[str]], required: tuple[str, ...], name: str) -> tuple[int, dict[str, int]]:
    for index, row in enumerate(rows):
        names = [cell.lower() for cell in row]
        if "unit" in names and "status" in names:
            missing = [column for column in required if column not in names]
            if missing:
                raise Unreadable("%s is missing the column(s): %s" % (name, ", ".join(missing)))
            repeated = sorted({column for column in names if column and names.count(column) > 1})
            if repeated:
                raise Unreadable("%s has the column(s) twice: %s" % (name, ", ".join(repeated)))
            return index, {column: position for position, column in enumerate(names)}
    raise Unreadable("%s has no header row with Unit and Status" % name)


def _key(property_name: str, unit: str) -> tuple[str, str]:
    return " ".join(property_name.lower().split()), " ".join(unit.lower().split())


def _add(units: dict, unit: Unit, name: str) -> None:
    key = _key(unit.property, unit.unit)
    if key in units:
        raise Unreadable("%s lists %s unit %s twice" % (name, unit.property, unit.unit))
    units[key] = unit


def read_export(path: Path) -> dict[tuple[str, str], Unit]:
    rows = _rows(path)
    start, col = _header(rows, EXPORT_REQUIRED, "the AppFolio export")
    units: dict[tuple[str, str], Unit] = {}
    banner, total_stated, per_property = "", None, 0
    for number, row in enumerate(rows[start + 1:], start=start + 2):
        cells = row + [""] * (len(col) - len(row))
        if not any(cells):
            continue
        footer = _FOOTER_RE.fullmatch(cells[0])
        if footer:
            stated = int(footer.group(2))
            if footer.group(1):
                total_stated = stated
            elif stated != per_property:
                raise Unreadable("line %d says %d units, %d were read above it" % (number, stated, per_property))
            per_property = 0
            continue
        if cells[0] and not any(cells[1:]):
            banner, per_property = cells[0], 0
            continue
        where = "export line %d" % number
        status_text = cells[col["status"]]
        status = STATUS_MAP.get(status_text.lower())
        if status is None:
            raise Unreadable("%s: unknown unit status %r" % (where, status_text))
        property_name = cells[col["property"]] if "property" in col else banner
        if not property_name:
            raise Unreadable("%s: no property (export a Property column, or group the report by property)" % where)
        if not cells[col["unit"]]:
            raise Unreadable("%s: no unit" % where)
        lease_end = day(cells[col["lease to"]], where) if "lease to" in col else None
        _add(units, Unit(property_name, cells[col["unit"]], status, cells[col["tenant"]], money(cells[col["rent"]], where), lease_end,
                         money(cells[col["past due"]], where) or Decimal("0"), status_text.lower()), "the AppFolio export")
        per_property += 1
    if not units:
        raise Unreadable("the AppFolio export has no units")
    if total_stated is not None and total_stated != len(units):
        raise Unreadable("the export footer says %d units, %d were read (a cut off or filtered file)" % (total_stated, len(units)))
    return units


def read_master(path: Path) -> dict[tuple[str, str], Unit]:
    rows = _rows(path)
    start, col = _header(rows, MASTER_REQUIRED, "the master sheet")
    units: dict[tuple[str, str], Unit] = {}
    for number, row in enumerate(rows[start + 1:], start=start + 2):
        cells = row + [""] * (len(col) - len(row))
        if not any(cells):
            continue
        where = "master line %d" % number
        status = MASTER_STATUSES.get(cells[col["status"]].lower())
        if status is None:
            raise Unreadable("%s: status %r is not Occupied, Notice, Vacant or Leased" % (where, cells[col["status"]]))
        if not cells[col["property"]] or not cells[col["unit"]]:
            raise Unreadable("%s: no property or unit" % where)
        lease_end = day(cells[col["lease end"]], where) if "lease end" in col else None
        _add(units, Unit(cells[col["property"]], cells[col["unit"]], status, cells[col["tenant"]], money(cells[col["rent"]], where), lease_end),
             "the master sheet")
    if not units:
        raise Unreadable("the master sheet has no units")
    return units


def _match_properties(export: dict, master: dict) -> dict:
    """AppFolio banners read 'address - name'; the sheet may use the whole banner or either part. A name that fits two banners is refused."""
    aliases: dict[str, set[str]] = {}
    for full, _ in export:
        for alias in [full, *full.split(" - ")]:
            aliases.setdefault(alias, set()).add(full)
    matched: dict[tuple[str, str], Unit] = {}
    for (name, unit_id), unit in master.items():
        found = {name} if name in aliases.get(name, set()) else aliases.get(name, {name})
        if len(found) > 1:
            raise Unreadable("property %r in the master sheet fits more than one property in the export" % unit.property)
        key = (next(iter(found)), unit_id)
        if key in matched:
            raise Unreadable("the master sheet names %s unit %s under two property spellings" % (unit.property, unit.unit))
        matched[key] = unit
    return matched


def _words(text: str) -> str:
    """Tenant names compared without case, punctuation or order, so 'Doe, Jane' is 'Jane Doe'."""
    return " ".join(sorted(re.findall(r"\w+", text.lower())))


def _show(value) -> str:
    return "" if value is None else str(value)


def reconcile(export: dict, master: dict, *, min_past_due: Decimal = Decimal("0")) -> list[Item]:
    master = _match_properties(export, master)
    items: list[Item] = []
    for key in sorted(set(export) | set(master)):
        ours, theirs = master.get(key), export.get(key)
        any_side = theirs or ours
        add = lambda kind, field, a, b: items.append(Item(kind, any_side.property, any_side.unit, field, a, b))  # noqa: E731
        if theirs is None:
            add("mismatch", "unit", "listed", "not in export")
            continue
        new_vacancy = theirs.source_status in NEEDS_LISTING and (ours is None or ours.status != theirs.status)
        if new_vacancy:
            add("new vacancy", "status", ours.status if ours else "not in sheet", theirs.source_status)
        if theirs.past_due > 0 and theirs.past_due >= min_past_due:
            add("late balance", "past due", "", _show(theirs.past_due))
        if ours is None:
            if not new_vacancy:
                add("mismatch", "unit", "not in sheet", "listed")
            continue
        if ours.status != theirs.status and not new_vacancy:
            add("mismatch", "status", ours.status, theirs.status)
        if _words(ours.tenant) != _words(theirs.tenant):
            add("mismatch", "tenant", ours.tenant, theirs.tenant)
        # A vacant unit has no rent in either file; compare only when both state one, or the sheet states one and an occupied unit does not.
        if ours.rent != theirs.rent and theirs.rent is not None:
            add("mismatch", "rent", _show(ours.rent), _show(theirs.rent))
        elif theirs.rent is None and ours.rent is not None and theirs.status in ("Occupied", "Notice"):
            add("mismatch", "rent", _show(ours.rent), "")
        if ours.lease_end and theirs.lease_end and ours.lease_end != theirs.lease_end:
            add("mismatch", "lease end", ours.lease_end.isoformat(), theirs.lease_end.isoformat())
    return items


def _safe(cell: str) -> str:
    """A tenant name is someone else's text: keep a spreadsheet from running it as a formula."""
    return "'" + cell if cell[:1] in ("=", "+", "-", "@", "\t", "\r") else cell


def write_review(items: list[Item], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(REVIEW_HEADER)
        for item in items:
            writer.writerow([_safe(c) for c in (item.kind, item.property, item.unit, item.field, item.master, item.appfolio)] + [""])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check an AppFolio rent roll export against a master rent roll sheet.")
    parser.add_argument("--export", required=True, type=Path, help="AppFolio Rent Roll export (CSV)")
    parser.add_argument("--master", required=True, type=Path, help="master rent roll sheet (CSV)")
    parser.add_argument("--out", required=True, type=Path, help="review list to write (CSV)")
    parser.add_argument("--min-past-due", default="0", help="smallest past due amount to list")
    args = parser.parse_args(argv)
    try:
        if args.out.resolve() in (args.export.resolve(), args.master.resolve()):
            raise Unreadable("--out must not be one of the input files")
        floor = money(args.min_past_due, "--min-past-due") or Decimal("0")
        items = reconcile(read_export(args.export), read_master(args.master), min_past_due=floor)
        write_review(items, args.out)
    except (Unreadable, OSError, UnicodeDecodeError, csv.Error) as error:
        print("Stopped, nothing written: %s" % error, file=sys.stderr)
        return 2
    for kind in ("new vacancy", "mismatch", "late balance"):
        print("%-13s %d" % (kind, sum(1 for item in items if item.kind == kind)))
    print("review list: %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
