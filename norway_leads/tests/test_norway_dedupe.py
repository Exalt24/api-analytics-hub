from __future__ import annotations

import random

import pytest

from norway_leads.dedupe import Candidate, Existing, dedupe


def _c(org, name="tak", *phones, strength=()):
    return Candidate(org, name, frozenset(phones), strength)


def test_same_phone_and_same_name_is_one_business_and_the_stronger_record_stays():
    verdicts = dedupe([_c("1", "tak", "91234567", strength=(2024,)), _c("2", "tak", "91234567", strength=(2025,))])
    assert verdicts["1"].duplicate_of == "2" and verdicts["1"].reason == "phone_and_name"
    assert "2" not in verdicts


def test_a_shared_phone_with_another_name_is_flagged_on_both_and_neither_is_removed():
    verdicts = dedupe([_c("1", "tak", "91234567"), _c("2", "maler", "91234567")])
    assert [verdicts[org].duplicate_of for org in ("1", "2")] == ["", ""]
    assert "same phone, other name: 2" in verdicts["1"].conflict and "same phone, other name: 1" in verdicts["2"].conflict


def test_a_shared_name_with_another_phone_is_flagged_not_merged():
    verdicts = dedupe([_c("1", "tak", "91234567"), _c("2", "tak", "41234567"), _c("3", "tak")])
    assert all(not verdict.duplicate_of and "same name, phone does not match" in verdict.conflict for verdict in verdicts.values())
    assert len(verdicts) == 3


def test_the_existing_file_org_number_settles_it():
    verdicts = dedupe([_c("1", "tak", "91234567")], [Existing(org_number="1", name_key="something else")])
    assert verdicts["1"].duplicate_of == "existing"


@pytest.mark.parametrize("row", [
    Existing(phones=frozenset({"91234567"})), Existing(name_key="tak"), Existing(name_key="tak", phones=frozenset({"91234567"})),
])
def test_an_existing_row_without_org_number_matches_when_every_shared_key_agrees(row):
    assert dedupe([_c("1", "tak", "91234567")], [row])["1"].duplicate_of == "existing"


@pytest.mark.parametrize("row", [
    Existing(name_key="maler", phones=frozenset({"91234567"})),             # phone agrees, name does not
    Existing(name_key="tak", phones=frozenset({"41234567"})),               # name agrees, phone does not
    Existing(org_number="9", phones=frozenset({"91234567"})),               # another org number
])
def test_a_disagreeing_existing_row_is_a_conflict_and_the_record_stays(row):
    verdict = dedupe([_c("1", "tak", "91234567")], [row])["1"]
    assert not verdict.duplicate_of and "existing record" in verdict.conflict


def test_records_without_name_or_phone_never_match_each_other():
    assert dedupe([_c("1", ""), _c("2", "")], [Existing(org_number="7")]) == {}


def _world(rng: random.Random):
    """Few names and phones, so shared keys, look-alikes, chains and records with nothing all happen."""
    names = ["", "tak", "maler", "rør", "bygg"]
    numbers = ["91234567", "41234567", "22123456", "90000001", "40000002"]
    records = [Candidate(str(100 + i), rng.choice(names), frozenset(rng.sample(numbers, rng.choice([0, 1, 1, 2]))),
                         (rng.choice([0, 2024, 2025]), rng.randrange(2))) for i in range(rng.randrange(1, 25))]
    existing = [Existing(rng.choice(["", "", str(100 + rng.randrange(30))]), rng.choice(names),
                         frozenset(rng.sample(numbers, rng.choice([0, 1])))) for _ in range(rng.randrange(0, 4))]
    return records, [row for row in existing if row.org_number or row.name_key or row.phones]


@pytest.mark.parametrize("seed", range(300))
def test_rules_hold_in_random_worlds(seed):
    rng = random.Random(seed)
    records, existing = _world(rng)
    verdicts = dedupe(records, existing)
    by_org = {record.org_number: record for record in records}
    kept = [record for record in records if not (record.org_number in verdicts and verdicts[record.org_number].duplicate_of)]

    shuffled = records[:]
    rng.shuffle(shuffled)
    assert dedupe(shuffled, existing[::-1]).keys() == verdicts.keys()
    assert {o: v.duplicate_of for o, v in dedupe(shuffled, existing).items()} == {o: v.duplicate_of for o, v in verdicts.items()}

    for org, verdict in verdicts.items():
        target = by_org.get(verdict.duplicate_of)
        if verdict.reason == "phone_and_name":
            record = by_org[org]
            assert target in kept and record.name_key and target.name_key == record.name_key and record.phones & target.phones
            assert target.strength >= record.strength
        elif verdict.reason == "existing":
            record = by_org[org]
            assert any(row.org_number == org or (not row.org_number and (row.phones & record.phones
                       or (row.name_key and row.name_key == record.name_key))) for row in existing)
    for index, one in enumerate(kept):
        for other in kept[index + 1:]:
            same_phone, same_name = bool(one.phones & other.phones), bool(one.name_key) and one.name_key == other.name_key
            assert not (same_phone and same_name), "one business was kept twice"
            if same_phone or same_name:
                assert verdicts[one.org_number].conflict and verdicts[other.org_number].conflict
    assert not any(record.org_number == row.org_number for record in kept for row in existing)
