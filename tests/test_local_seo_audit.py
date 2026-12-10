"""The local SEO audit (app/seo/local_audit.py): the normal forms, the completeness score, name/address/phone consistency against a page and a citations list, and review velocity.

Everything runs on files in tests/fixtures/seo and on seeded random review dates, with no network. The review windows are checked against a second, deliberately plain count (days between
dates) over random worlds, and the boundary days (the 30th, 90th and 180th day back) are pinned one by one, because an off-by-one there silently moves a review between two windows.
"""
from __future__ import annotations

import itertools
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.seo import local_audit as la  # noqa: E402
from app.seo.html_scan import scan  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "seo"
AS_OF = date(2026, 11, 30)
PROFILE = json.loads((FIX / "profile.json").read_text(encoding="utf-8"))
PAGE = (FIX / "landing_page.html").read_text(encoding="utf-8")
CITATIONS = (FIX / "citations.csv").read_text(encoding="utf-8")


def reviews_csv(days_back: list[int], stars: list[float] | None = None) -> str:
    rows = ["date,rating"]
    for i, n in enumerate(days_back):
        rows.append("%s,%s" % ((AS_OF - timedelta(days=n)).isoformat(), stars[i] if stars else ""))
    return "\n".join(rows)


# ------------------------------------------------------------------------------------------------------- normal forms

PHONE_FORMS = ("{a}{b}{c}", "({a}) {b}-{c}", "{a}-{b}-{c}", "{a}.{b}.{c}", "+1 {a}-{b}-{c}", "1 ({a}) {b} {c}", "+1{a}{b}{c}", "{a} {b} {c} ext 12", "{a}-{b}-{c} x5")


@pytest.mark.parametrize("form", PHONE_FORMS)
def test_every_phone_format_has_one_normal_form(form):
    assert la.normalize_phone(form.format(a="604", b="555", c="0142")) == "6045550142"


def test_a_philippine_country_code_is_dropped_and_a_different_number_is_not_merged():
    assert la.normalize_phone("+63 917 555 0142") == "9175550142"
    assert la.normalize_phone("604-555-0142") != la.normalize_phone("604-555-0199")


ADDRESS_PAIRS = (("123 Main St., Ste 4", "123 main street suite 4"), ("45 Oak Ave", "45 Oak Avenue"), ("9 King Rd.", "9 king road"), ("1 A Blvd #2", "1 a boulevard 2"),
                 ("77 N Pine Dr", "77 north pine drive"))


@pytest.mark.parametrize("a,b", ADDRESS_PAIRS)
def test_address_abbreviations_agree(a, b):
    assert la.normalize_address(a) == la.normalize_address(b)


@pytest.mark.parametrize("a,b", (("123 Main St", "321 Main St"), ("123 Main St Suite 4", "123 Main St Suite 5"), ("9 King Rd", "9 King Ave")))
def test_a_different_number_unit_or_street_type_is_a_different_address(a, b):
    assert la.normalize_address(a) != la.normalize_address(b)


def test_company_suffixes_and_ampersands_in_names():
    assert la.normalize_name("Ridgeline Roofing, Ltd.") == la.normalize_name("The Ridgeline Roofing")
    assert la.normalize_name("Ridgeline Roofing & Siding") != la.normalize_name("Ridgeline Roofing")


# ------------------------------------------------------------------------------------------------------- completeness

def test_fixture_profile_score_and_what_is_missing():
    g = la.gbp_completeness(PROFILE)
    assert g["missing"] == ["Attributes", "Opening date"]
    assert {t["field"] for t in g["thin"]} == {"Hours for all seven days", "Description of 250 to 750 characters", "Services (three or more)", "Photos (ten or more)", "Reply to reviews"}
    assert g["score"] == 72            # 63 full marks + 9 for five thin fields at half weight


def test_a_complete_profile_scores_100_and_an_empty_one_zero():
    full = dict(PROFILE, hours={d: "8-5" for d in la.DAYS}, description="x" * 300, services=["a", "b", "c"], attributes=["wheelchair accessible"], photos=12, opening_date="2015-03-01",
                review_reply_rate=0.9)
    assert la.gbp_completeness(full)["score"] == 100
    assert la.gbp_completeness({})["score"] == 0


def test_description_length_limits_are_inclusive():
    for n, ok in ((249, False), (250, True), (750, True), (751, False)):
        thin = [t["field"] for t in la.gbp_completeness(dict(PROFILE, description="x" * n))["thin"]]
        assert ("Description of 250 to 750 characters" not in thin) is ok


# ------------------------------------------------------------------------------------------------------- consistency

def test_nap_from_the_fixture_page_reads_json_ld():
    nap = la.nap_from_page(scan(PAGE))
    assert (nap.name, nap.phone) == ("Ridgeline Roofing Ltd.", "+1 604-555-0142")
    assert nap.address == "123 Main St. Vancouver BC V6A 1A1"


def test_nap_falls_back_to_tel_and_address_tags_without_json_ld():
    html = "<h1>Acme Plumbing</h1><a href='tel:6045550100'>call</a><address>9 King Rd, Burnaby</address>"
    nap = la.nap_from_page(scan(html))
    assert (nap.name, nap.phone, nap.address) == ("Acme Plumbing", "6045550100", "9 King Rd, Burnaby")


def test_citations_against_the_profile_separate_formatting_from_real_mismatches():
    rep = la.nap_report(la.nap_from_profile(PROFILE), [la.nap_from_page(scan(PAGE))] + la.nap_from_citations(CITATIONS))
    by = {r["source"]: r for r in rep["rows"]}
    assert (by["site"]["name"], by["site"]["address"], by["site"]["phone"]) == ("same", "same", "same")
    assert (by["yellowpages.example"]["name"], by["yellowpages.example"]["address"], by["yellowpages.example"]["phone"]) == ("format", "format", "format")
    assert rep["mismatches"] == [("directory-b.example", "name"), ("directory-c.example", "address"), ("directory-d.example", "phone")]
    assert by["directory-e.example"]["address"] == "absent" and by["directory-e.example"]["phone"] == "absent"


# ------------------------------------------------------------------------------------------------------- review velocity

@pytest.mark.parametrize("back,window", ((0, "last_30"), (29, "last_30"), (30, "last_90"), (89, "last_90"), (90, "previous_90"), (179, "previous_90"), (180, "last_365"), (364, "last_365")))
def test_each_boundary_day_lands_in_the_right_window(back, window):
    v = la.review_velocity(la.parse_reviews(reviews_csv([back])), AS_OF)
    counts = {k: v[k] for k in ("last_30", "last_90", "previous_90", "last_365")}
    expected = {"last_30": 0, "last_90": 0, "previous_90": 0, "last_365": 0}
    if window == "last_30":
        expected.update(last_30=1, last_90=1, last_365=1)
    elif window == "last_90":
        expected.update(last_90=1, last_365=1)
    elif window == "previous_90":
        expected.update(previous_90=1, last_365=1)
    else:
        expected.update(last_365=1)
    assert counts == expected


def test_a_review_dated_after_the_as_of_day_is_ignored_and_a_bad_date_is_skipped():
    text = "date,rating\n%s,5\n2026-12-15,5\nnot a date,4\n" % AS_OF.isoformat()
    assert la.review_velocity(la.parse_reviews(text), AS_OF)["total"] == 1


@pytest.mark.parametrize("seed", range(40))
def test_windows_match_a_plain_day_count_on_random_worlds(seed):
    rng = random.Random(seed)
    back = [rng.randint(0, 420) for _ in range(rng.randint(0, 80))]
    stars = [float(rng.randint(1, 5)) for _ in back]
    v = la.review_velocity(la.parse_reviews(reviews_csv(back, stars)), AS_OF)
    assert v["last_30"] == sum(1 for n in back if n < 30)
    assert v["last_90"] == sum(1 for n in back if n < 90)
    assert v["previous_90"] == sum(1 for n in back if 90 <= n < 180)
    assert v["last_365"] == sum(1 for n in back if n < 365)
    first = date(int(v["months"][0][0][:4]), int(v["months"][0][0][5:]), 1)
    assert sum(c for _m, c in v["months"]) == sum(1 for n in back if (AS_OF - timedelta(days=n)) >= first)
    recent = [s for n, s in zip(back, stars) if n < 90]
    assert v["low_ratings_last_90"] == sum(1 for s in recent if s <= 2)
    assert v["average_stars_last_90"] == (round(sum(recent) / len(recent), 2) if recent else None)
    assert v["days_since_last"] == (min(back) if back else None)


def test_stalled_and_slowing_flags_and_the_competitor_gap():
    ours = la.review_velocity(la.parse_reviews(reviews_csv([70, 80, 85] + [100 + i for i in range(10)])), AS_OF)
    assert any("no review in the last 30 days" in f for f in ours["flags"])
    assert any("no review for 70 days" == f for f in ours["flags"])
    assert any("the last 90 days brought 3 reviews against 10" in f for f in ours["flags"])
    rival = la.review_velocity(la.parse_reviews(reviews_csv(list(range(0, 80, 5)))), AS_OF)
    gap = la.velocity_gap(ours, rival)
    assert gap["behind"] and gap["difference"] == 3 - 16 and gap["ratio"] == round(3 / 16, 2)


# ------------------------------------------------------------------------------------------------------- the whole audit

def test_audit_orders_the_fix_list_and_renders():
    result = la.audit(PROFILE, PAGE, CITATIONS, reviews_csv([40, 70, 75]), AS_OF, reviews_csv(list(range(0, 80, 5))))
    first = result["fix_first"]
    assert first[0].startswith("directory-b.example: name differs")
    assert first[1].startswith("directory-c.example: address differs") and first[2].startswith("directory-d.example: phone differs")
    assert any(i.startswith("profile: Attributes is missing") for i in first)
    assert first.index("profile: Attributes is missing") > first.index(next(i for i in first if i.startswith("no review")))
    text = la.render(result)
    assert "GBP completeness: 72 of 100" in text and "Fix first" in text


def test_a_deliberate_breakage_of_the_window_edge_is_caught(monkeypatch):
    """The boundary tests must turn red if the 90 day window were one day too long: prove it by running the same check against a broken count."""
    parsed = la.parse_reviews(reviews_csv([90]))
    assert la.review_velocity(parsed, AS_OF)["last_90"] == 0
    original = la._count
    monkeypatch.setattr(la, "_count", lambda reviews, start, end: original(reviews, start - timedelta(days=1), end))
    assert la.review_velocity(parsed, AS_OF)["last_90"] == 1      # the broken window moves a day-90 review in, which the boundary test above refuses


def test_cli_runs_on_the_fixtures_and_refuses_a_missing_profile(tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import local_seo_audit as cli
    rev = tmp_path / "reviews.csv"
    rev.write_text(reviews_csv([3, 40, 100]), encoding="utf-8")
    code = cli.main(["--profile", str(FIX / "profile.json"), "--page", str(FIX / "landing_page.html"), "--citations", str(FIX / "citations.csv"), "--reviews", str(rev), "--as-of", AS_OF.isoformat()])
    out = capsys.readouterr().out
    assert code == 0 and "Local SEO audit: Ridgeline Roofing Ltd." in out and "Review velocity: 1 in 30 days" in out
    assert cli.main(["--profile", str(tmp_path / "missing.json")]) == 2


def test_every_phone_format_pair_agrees_across_a_generated_table():
    forms = [f.format(a="604", b="555", c="0142") for f in PHONE_FORMS]
    for x, y in itertools.permutations(forms, 2):
        assert la.normalize_phone(x) == la.normalize_phone(y)
