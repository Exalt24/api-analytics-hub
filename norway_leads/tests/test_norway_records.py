from __future__ import annotations

import pytest

from norway_leads.normalize import email_address, name_key, phone_kind, split_phones
from norway_leads.records import build_record
from norway_leads.tests.fixtures import CONSULTING, ROOFING, entity
from norway_leads.trades import TRADE_CODES, trade_for


def _build(item):
    return build_record(item, checked="2026-01-02", source="bulk")


@pytest.mark.parametrize("raw,digits,kind", [
    ("412 34 567", "41234567", "mobile"), ("+47 912 34 567", "91234567", "mobile"), ("004791234567", "91234567", "mobile"),
    ("4791234567", "91234567", "mobile"), ("22 12 34 56", "22123456", "landline"), ("51-23-45-67", "51234567", "landline"),
    ("81523456", "81523456", "other"), ("47123456", "47123456", "mobile"),
])
def test_phone_numbers_are_normalised_and_classified(raw, digits, kind):
    assert split_phones(raw) == ([(digits, kind)], 0)
    assert phone_kind(digits) == kind


@pytest.mark.parametrize("raw", ["1234", "912345678", "+46 70 123 45 67", "99999999", "00000000", "ring oss"])
def test_what_is_not_a_norwegian_number_is_counted_not_guessed(raw):
    assert split_phones(raw) == ([], 1)


def test_two_numbers_in_one_field_and_a_repeat_across_fields():
    assert split_phones("22 12 34 56 / 912 34 567", "91234567") == ([("22123456", "landline"), ("91234567", "mobile")], 0)


def test_name_key_drops_legal_form_case_and_punctuation_but_keeps_norwegian_letters():
    assert name_key("  Eksempel & Sønn Tak AS ") == name_key("EKSEMPEL SØNN TAK ENK") == "eksempel sønn tak"
    assert name_key("Bø Tak AS") != name_key("Bo Tak AS")
    assert name_key("AS") == "as"


def test_email_takes_the_first_address():
    assert email_address("Post@Eksempel.invalid; annen@eksempel.invalid") == "post@eksempel.invalid"
    assert email_address("ingen") == email_address(None) == ""


@pytest.mark.parametrize("extra,reason", [
    ({"konkurs": True}, "bankrupt"), ({"underAvvikling": True}, "winding_up"),
    ({"underTvangsavviklingEllerTvangsopplosning": True}, "forced_dissolution"), ({"slettedato": "2026-01-01"}, "dissolved"),
    ({"tvangsopplostPgaManglendeRegnskapDato": "2026-01-01"}, "forced_dissolution"),
    ({"underUtenlandskInsolvensbehandlingDato": "2026-01-01"}, "bankrupt"),
])
def test_bankrupt_winding_up_and_dissolved_are_dropped(extra, reason):
    assert _build(entity(1, **extra)) == (None, reason)


@pytest.mark.parametrize("form", ["FLI", "BRL", "ESEK", "KBO", "ORGL", "STI", "UTLA"])
def test_only_trading_organisation_forms_are_leads(form):
    assert _build(entity(1, form=form)) == (None, "not_a_business")


def test_a_trade_goes_to_list_a_with_or_without_a_website():
    record, _ = _build(entity(1, website="www.eksempel.invalid", mobile="412 34 567", phone="22 12 34 56", email="a@eksempel.invalid"))
    assert (record["list"], record["trade"], record["trade_match"], record["website_status"]) == ("A", "roofing", "primary", "registered")
    assert (record["mobile"], record["other_phone"], record["phones"]) == ("41234567", "22123456", "41234567 22123456")
    assert record["source_link"].endswith("/enheter/999000001")
    assert (record["accounts_year"], record["vat_registered"], record["date_checked"]) == (2025, 1, "2026-01-02")


def test_a_mobile_written_in_the_telephone_field_is_still_the_mobile():
    record, _ = _build(entity(1, phone="912 34 567"))
    assert (record["mobile"], record["other_phone"]) == ("91234567", "")


def test_another_industry_is_list_b_only_without_a_website():
    record, _ = _build(entity(1, codes=(CONSULTING,)))
    assert (record["list"], record["trade"], record["website_status"]) == ("B", "", "not checked")
    assert _build(entity(1, codes=(CONSULTING,), website="eksempel.invalid")) == (None, "has_website_not_a_trade")


def test_a_trade_as_a_secondary_code_still_counts_and_says_so():
    record, _ = _build(entity(1, codes=(CONSULTING, ROOFING)))
    assert (record["list"], record["trade_match"], record["industry_code"]) == ("A", "secondary", "70.200")
    assert record["services"] == "70.200 Bedriftsrådgivning; 43.410 Takarbeid"


def test_the_codes_are_sn2025_where_43_910_is_masonry_and_43_410_is_roofing():
    assert trade_for(["43.410"]) == ("roofing", "primary")
    assert trade_for(["43.910"])[0] == "masonry"
    assert trade_for(["70.200"]) == ("", "")
    assert all(len(code) == 6 and text and label for code, (text, label) in TRADE_CODES.items())


def test_a_trade_without_its_own_code_is_marked_only_when_the_business_names_it():
    plain, _ = _build(entity(1, codes=(("43.320", "Snekkerarbeid"),)))
    named, _ = _build(entity(2, "EKSEMPEL GARASJEPORT AS", codes=(("43.320", "Snekkerarbeid"),), aktivitet=["Montering og baderomsarbeid."]))
    assert (plain["trade"], plain["mentioned"]) == ("carpentry", "")
    assert (named["trade"], named["mentioned"]) == ("carpentry", "bathroom; garage doors")
    other, _ = _build(entity(3, "EKSEMPEL SOLCELLE AS", codes=(CONSULTING,)))
    assert (other["list"], other["mentioned"]) == ("B", "")


def test_a_hidden_employee_count_is_still_evidence():
    record, _ = _build(entity(1, accounts=None, vat=False, harRegistrertAntallAnsatte=True))
    assert (record["has_employees"], record["employees"], record["accounts_year"]) == (1, None, None)
