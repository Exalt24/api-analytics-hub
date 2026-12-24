from __future__ import annotations

import csv
import json
import random

import pytest

from norway_leads import __main__ as cli
from norway_leads import pipeline, report, source
from norway_leads.records import build_record
from norway_leads.store import Store
from norway_leads.tests.fixtures import CONSULTING, ROOFING, FakeRegister, bulk_file, entity
from norway_leads.websites import SiteResult


@pytest.fixture
def store(tmp_path):
    opened = Store(tmp_path / "leads.sqlite")
    yield opened
    opened.close()


def _state(store):
    return {row["org_number"]: tuple(row) for row in store.rows()}


class _Found:
    def check(self, org_number, name, email=""):
        return SiteResult("verified", f"https://{org_number}.invalid/", "org number on page", "name")


def test_collect_counts_what_it_drops_and_why(store):
    items = [entity(1, mobile="91234567"), entity(2, codes=(CONSULTING,)), entity(3, konkurs=True), entity(4, underAvvikling=True),
             entity(5, form="FLI"), entity(6, codes=(CONSULTING,), website="x.invalid"), entity(1, mobile="91234567")]
    stats = pipeline.collect(store, items, checked="2026-01-02")
    assert stats == {"read": 7, "repeated_org_numbers": 1, "inactive": {"bankrupt": 1, "winding_up": 1},
                     "not_listed": {"has_website_not_a_trade": 1, "not_a_business": 1}, "unreadable_phones": 0}
    assert sorted(_state(store)) == ["999000001", "999000002"]


def test_a_source_that_fails_or_shrinks_keeps_the_old_records(store):
    pipeline.collect(store, [entity(n) for n in range(10)])
    before = _state(store)

    def broken():
        yield entity(1)
        raise source.SourceError("cut off")

    for bad in (broken(), [], [entity(1)]):
        with pytest.raises(source.SourceError):
            pipeline.collect(store, bad)
        assert _state(store) == before
    pipeline.collect(store, [entity(1)], force=True)
    assert len(_state(store)) == 1


def test_a_website_check_survives_a_reload_until_the_name_changes(store):
    pipeline.collect(store, [entity(1, "GAMMEL TAK AS")])
    assert pipeline.check_websites(store, _Found())["done"] == 1
    pipeline.collect(store, [entity(1, "GAMMEL TAK AS")])
    assert next(iter(store.rows()))["website_status"] == "verified"
    pipeline.collect(store, [entity(1, "NY TAK AS")])
    assert next(iter(store.rows()))["website_status"] == "not checked"
    pipeline.check_websites(store, _Found())
    pipeline.collect(store, [entity(1, "NY TAK AS", website="registrert.invalid")])
    row = next(iter(store.rows()))
    assert (row["website"], row["website_status"]) == ("registrert.invalid", "registered")


def test_the_website_sample_is_capped_fixed_and_resumes(store):
    pipeline.collect(store, [entity(n) for n in range(30)])
    first = [row["org_number"] for row in pipeline.website_sample(store, 10, seed=1)]
    assert pipeline.check_websites(store, _Found(), limit=4)["done"] == 4
    again = pipeline.check_websites(store, _Found(), limit=10)
    assert (again["done"], again["left"]) == (6, 0)
    assert {row["org_number"] for row in store.rows("website_status = 'verified'")} == set(first)
    assert pipeline.check_websites(store, _Found(), limit=10)["done"] == 0


def test_update_needs_a_collect_first(store):
    with pytest.raises(source.SourceError, match="collect"):
        pipeline.update(store, FakeRegister().client())


def test_a_failed_update_changes_nothing_and_the_next_run_applies_it(store):
    register = FakeRegister()
    pipeline.collect(store, [entity(1), entity(2)])
    register.change(entity(1, "NYTT NAVN AS"))
    register.change(entity(2), "Sletting")
    before = _state(store)
    register.failures = [500] * 5
    with pytest.raises(source.SourceError):
        pipeline.update(store, register.client(), sleep=lambda _: None)
    assert _state(store) == before and store.get("feed")["last_id"] is None
    register.failures = [503]
    assert pipeline.update(store, register.client(), sleep=lambda _: None) == {
        "events": 2, "businesses": 2, "added_or_changed": 1, "removed": 1}
    assert [row["name"] for row in store.rows()] == ["NYTT NAVN AS"] and store.get("feed")["last_id"] == 2
    pipeline.update(store, register.client(), checked="2026-01-03")
    assert report.build_report(store)["updates_since_load"] == {
        "runs": 2, "events": 2, "businesses": 2, "added_or_changed": 1, "removed": 1, "last_date": "2026-01-03"}
    pipeline.collect(store, [entity(1, "NYTT NAVN AS")])
    assert report.build_report(store)["updates_since_load"] is None


@pytest.mark.parametrize("kind", ["Sletting", "Fjernet"])
def test_a_removal_event_removes_the_record_even_if_the_register_still_answers_for_it(store, kind):
    register = FakeRegister()
    pipeline.collect(store, [entity(1), entity(2)])
    register.change(entity(1), kind)
    register.entities["999000001"] = entity(1)
    assert pipeline.update(store, register.client())["removed"] == 1
    assert sorted(_state(store)) == ["999000002"]
    assert len(register.requests) == 1, "a removed business is not asked for again"


def _random_entity(rng: random.Random, number: int) -> dict:
    return entity(number, rng.choice(["TAK EN AS", "TAK TO AS", f"EGEN {number} AS"]),
                  codes=(rng.choice([ROOFING, CONSULTING]),), form=rng.choice(["AS", "AS", "ENK", "FLI"]),
                  mobile=rng.choice(["", "91234567", "41234567", f"9{number:07d}"]),
                  website=rng.choice(["", "", "x.invalid"]), konkurs=rng.random() < 0.15, underAvvikling=rng.random() < 0.1)


@pytest.mark.parametrize("seed", range(60))
def test_following_the_feed_ends_where_a_fresh_load_would(tmp_path, seed):
    """Random worlds: businesses enter, leave, change, go bankrupt, gain a website; runs fail half way and are repeated."""
    rng = random.Random(seed)
    register = FakeRegister()
    register.entities = {item["organisasjonsnummer"]: item for item in (_random_entity(rng, n) for n in range(rng.randrange(1, 12)))}
    followed = Store(tmp_path / "followed.sqlite")
    pipeline.collect(followed, list(register.entities.values()) or [entity(99, form="FLI")], checked="2026-01-02")
    for _ in range(rng.randrange(1, 6)):
        for _ in range(rng.randrange(0, 6)):
            number = rng.randrange(0, 14)
            kind = rng.choice(["Endring", "Ny", "Endring", "Sletting", "Fjernet"])
            register.change(_random_entity(rng, number), kind)
        if rng.random() < 0.3:
            before = _state(followed)
            register.failures = [500, 500]
            with pytest.raises(source.SourceError):
                pipeline.update(followed, register.client(), checked="2026-01-02", attempts=2, sleep=lambda _: None)
            assert _state(followed) == before
        pipeline.update(followed, register.client(), checked="2026-01-02", sleep=lambda _: None)
        once = _state(followed)
        assert pipeline.update(followed, register.client(), checked="2026-01-02")["events"] == 0
        assert _state(followed) == once, "a repeated run changed something"

    expected = {}
    for item in register.entities.values():
        record, _ = build_record(item, checked="2026-01-02", source="bulk")
        if record:
            expected[record["org_number"]] = record
    got = {row["org_number"]: dict(row) for row in followed.rows()}
    assert got.keys() == expected.keys()
    for org, record in expected.items():
        for column in ("name", "list", "mobile", "website"):
            assert got[org][column] == record[column]
    for row in got.values():
        if row["duplicate_of"]:
            keeper = got[row["duplicate_of"]]
            assert (keeper["name_key"], keeper["duplicate_of"]) == (row["name_key"], "")
    followed.close()


def test_existing_records_file_is_read_with_norwegian_headers_and_semicolons(store, tmp_path):
    path = tmp_path / "egne.csv"
    path.write_text("Orgnr;Mobil;Navn\n999 000 001;;\n;+47 412 34 567;\n;;\n", encoding="utf-8-sig")
    assert store.load_existing(path) == 2
    pipeline.collect(store, [entity(1), entity(2, mobile="41234567"), entity(3)])
    assert [row["org_number"] for row in store.rows("duplicate_of = 'existing' ORDER BY org_number")] == ["999000001", "999000002"]
    path.write_text("kolonne\n1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        store.load_existing(path)


def test_report_counts_and_exports_leave_duplicates_out(store, tmp_path):
    pipeline.collect(store, [
        entity(1, "DOBBEL AS", mobile="91234567", email="a@eksempel.invalid"), entity(2, "DOBBEL AS", mobile="91234567"),
        entity(3, "=HYPERLINK(1) AS", codes=(CONSULTING,), phone="22123456", municipality="ANNENBY")])
    summary = report.build_report(store)
    assert summary["lists"]["A"]["records"] == 1 and summary["lists"]["A"]["with_mobile_and_email"] == 1
    assert summary["lists"]["B"]["landline_or_other_only"] == 1 and summary["duplicates_removed"]["phone_and_name"] == 1
    assert summary["by_municipality"] == {"EKSEMPELVIK": 1, "ANNENBY": 1} and summary["by_source"] == {"bulk": 2}
    assert summary["by_trade"] == {"roofing": 1}
    assert not any(word in json.dumps(summary) for word in ("DOBBEL", "91234567", "eksempel.invalid", "999000001"))
    assert report.export(store, tmp_path) == {"list_a.csv": 1, "list_b.csv": 1}
    with (tmp_path / "list_b.csv").open(encoding="utf-8-sig", newline="") as handle:
        assert next(csv.DictReader(handle))["name"] == "'=HYPERLINK(1) AS"


def test_the_command_line_is_idempotent_and_alerts_on_a_bad_file(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    bulk = bulk_file(tmp_path / "bulk.json.gz", [entity(1, mobile="91234567"), entity(2, codes=(CONSULTING,))])
    assert cli.main(["--data-dir", str(data), "collect", "--file", str(bulk)]) == 0
    first = [(data / name).read_bytes() for name in ("list_a.csv", "list_b.csv")]
    assert cli.main(["--data-dir", str(data), "collect", "--file", str(bulk)]) == 0
    assert [(data / name).read_bytes() for name in ("list_a.csv", "list_b.csv")] == first

    alerts = []
    monkeypatch.setattr(cli, "alert", lambda message, webhook="": alerts.append((message, webhook)))
    bulk.write_bytes(bulk.read_bytes()[:20])
    assert cli.main(["--data-dir", str(data), "--webhook", "https://hooks.invalid/x", "collect", "--file", str(bulk)]) == 1
    assert alerts and alerts[0][0].startswith("collect failed") and alerts[0][1] == "https://hooks.invalid/x"
    assert [(data / name).read_bytes() for name in ("list_a.csv", "list_b.csv")] == first
