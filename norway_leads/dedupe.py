"""Which records repeat one business, and which only look alike.

Org numbers are unique by the time records arrive here (the database key). Two different org numbers count as ONE business only when the phone
AND the company name agree. When only one of the two agrees, both records stay and each is marked with the other, for a person to decide.
An existing-records file works the same way: its org number settles it, otherwise every key that both sides have must agree.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

SHOWN = 3


@dataclass(frozen=True)
class Candidate:
    org_number: str
    name_key: str
    phones: frozenset[str]
    #: Higher is kept when two records are one business.
    strength: tuple = ()


@dataclass(frozen=True)
class Existing:
    org_number: str = ""
    name_key: str = ""
    phones: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Verdict:
    duplicate_of: str = ""      # an org number, or "existing"
    reason: str = ""            # "phone_and_name", "existing"
    conflict: str = ""


def _describe(label: str, others: list[str]) -> str:
    more = f" and {len(others) - SHOWN} more" if len(others) > SHOWN else ""
    return f"{label} {', '.join(others[:SHOWN])}{more}"


class _ExistingIndex:
    def __init__(self, rows: Iterable[Existing]) -> None:
        self.orgs: set[str] = set()
        self.by_phone: defaultdict[str, list[Existing]] = defaultdict(list)
        self.by_name: defaultdict[str, list[Existing]] = defaultdict(list)
        for row in rows:
            if row.org_number:
                self.orgs.add(row.org_number)
            for phone in row.phones:
                self.by_phone[phone].append(row)
            if row.name_key:
                self.by_name[row.name_key].append(row)

    def judge(self, record: Candidate) -> tuple[bool, str]:
        """(already known, conflict text)."""
        if record.org_number in self.orgs:
            return True, ""
        touching = [row for phone in record.phones for row in self.by_phone.get(phone, [])]
        touching += self.by_name.get(record.name_key, []) if record.name_key else []
        clashes = []
        for row in touching:
            phone_agrees = not row.phones or not record.phones or bool(row.phones & record.phones)
            name_agrees = not row.name_key or not record.name_key or row.name_key == record.name_key
            if not row.org_number and phone_agrees and name_agrees:
                return True, ""
            what = "phone" if row.phones & record.phones else "name"
            clashes.append(f"existing record shares the {what} but differs elsewhere")
        return False, clashes[0] if clashes else ""


def dedupe(records: Iterable[Candidate], existing: Iterable[Existing] = ()) -> dict[str, Verdict]:
    """A verdict for every record that is a duplicate or has a conflict; the rest are not in the result. The same input gives the same
    answer whatever order it arrives in."""
    known = _ExistingIndex(existing)
    ordered = sorted(records, key=lambda record: record.org_number)
    ordered.sort(key=lambda record: record.strength, reverse=True)
    by_phone: defaultdict[str, list[Candidate]] = defaultdict(list)
    by_name: defaultdict[str, list[Candidate]] = defaultdict(list)
    shared_phone: defaultdict[str, list[str]] = defaultdict(list)
    shared_name: defaultdict[str, list[str]] = defaultdict(list)
    verdicts: dict[str, Verdict] = {}
    external: dict[str, str] = {}

    for record in ordered:
        already, clash = known.judge(record)
        if already:
            verdicts[record.org_number] = Verdict(duplicate_of="existing", reason="existing")
            continue
        phone_matches = {other.org_number: other for phone in record.phones for other in by_phone.get(phone, [])}
        same = next((other for other in phone_matches.values() if record.name_key and other.name_key == record.name_key), None)
        if same is not None:
            verdicts[record.org_number] = Verdict(duplicate_of=same.org_number, reason="phone_and_name")
            continue
        if clash:
            external[record.org_number] = clash
        for other in sorted(phone_matches):
            shared_phone[record.org_number].append(other)
            shared_phone[other].append(record.org_number)
        for other in by_name.get(record.name_key, []) if record.name_key else []:
            if other.org_number not in phone_matches:
                shared_name[record.org_number].append(other.org_number)
                shared_name[other.org_number].append(record.org_number)
        for phone in record.phones:
            by_phone[phone].append(record)
        if record.name_key:
            by_name[record.name_key].append(record)

    for org_number in set(shared_phone) | set(shared_name) | set(external):
        parts = []
        if org_number in shared_phone:
            parts.append(_describe("same phone, other name:", sorted(shared_phone[org_number])))
        if org_number in shared_name:
            parts.append(_describe("same name, phone does not match:", sorted(shared_name[org_number])))
        if org_number in external:
            parts.append(external[org_number])
        verdicts[org_number] = Verdict(conflict="; ".join(parts))
    return verdicts
