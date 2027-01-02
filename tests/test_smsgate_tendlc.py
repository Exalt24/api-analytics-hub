"""The 10DLC compliance gate on made up tenants. Every rule has a test that passes it and one that breaks it, and a seeded property run checks the
two invariants that matter most: no tenant ever sends through another's number, and a send that was refused never counts against a cap."""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.smsgate.tendlc import Brand, BrandType, Campaign, ComplianceError, Registry, Status, may_ask_to_stop  # noqa: E402

NOON_UTC = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)       # 7 a.m. in New York, 6 a.m. in Chicago, 4 a.m. in Los Angeles
FROM = "+1" + "555" + "010" + "0111"
FROM_B = "+1" + "555" + "010" + "0222"
TO = "+1" + "555" + "020" + "0333"


def world(*, marketing=False, brand_type=BrandType.LOW_VOLUME_STANDARD, approved=True, verified=True, opt_in=True, cap=None) -> Registry:
    reg = Registry()
    reg.add_brand(Brand("t1", "b1", brand_type, tax_id=None if brand_type is BrandType.SOLE_PROPRIETOR else "tax-1",
                        status=Status.VERIFIED if verified else Status.PENDING, standard_daily_cap=cap))
    reg.add_campaign(Campaign("t1", "c1", "b1", "customer care", marketing, "You are opted out. No more texts.", "Help: reply STOP to end.",
                              status=Status.APPROVED if approved else Status.PENDING))
    reg.link_number("t1", "c1", FROM)
    if opt_in:
        reg.record_opt_in("t1", "c1", TO, NOON_UTC - timedelta(days=3))
    return reg


def check(reg, text="hello", *, tenant="t1", frm=FROM, to=TO, now=NOON_UTC, tz="America/Chicago"):
    return reg.check_send(tenant, frm, to, text, now=now, recipient_tz=tz)


def test_a_fully_registered_opted_in_send_is_allowed_and_counts_its_segments():
    d = check(world(), "a" * 200)
    assert d.allowed and d.reason == "ok" and d.segments == 2 and bool(d)


def test_a_number_that_belongs_to_another_tenant_is_refused():
    reg = world()
    assert check(reg, tenant="t2").reason == "number_not_owned"
    assert check(reg, frm=FROM_B).reason == "number_not_owned"


def test_a_pending_campaign_or_unverified_brand_blocks_us_traffic_but_not_other_countries():
    assert check(world(approved=False)).reason == "campaign_not_approved"
    assert check(world(verified=False)).reason == "brand_not_verified"
    reg = world(approved=False)
    reg.record_opt_in("t1", "c1", "+63" + "917" + "000" + "0000", NOON_UTC)
    assert check(reg, to="+63" + "917" + "000" + "0000").allowed          # 10DLC governs US destinations only


def test_a_stop_reply_blocks_the_next_send_and_start_reopens_it():
    reg = world()
    assert reg.handle_inbound("t1", FROM, TO, "stop") == "You are opted out. No more texts."
    assert check(reg).reason == "opted_out"
    assert reg.handle_inbound("t1", FROM, TO, " Start ") is None
    assert check(reg).allowed


def test_a_keyword_is_the_whole_message_not_a_word_inside_one():
    reg = world()
    assert reg.handle_inbound("t1", FROM, TO, "please stop calling me") is None
    assert reg.handle_inbound("t1", FROM, TO, "stop calling me please") is None        # starts with the word, still not the whole message
    assert check(reg).allowed
    assert reg.handle_inbound("t1", FROM, TO, "HELP") == "Help: reply STOP to end."


def test_a_stop_holds_for_every_number_of_the_campaign_and_for_one_tenant_only():
    reg = world()
    reg.link_number("t1", "c1", FROM_B)
    reg.handle_inbound("t1", FROM, TO, "STOP")
    assert check(reg).reason == "opted_out"
    assert check(reg, frm=FROM_B).reason == "opted_out"      # the person said stop to the campaign, not to one of its numbers
    del reg.numbers[FROM]
    assert check(reg, frm=FROM_B).reason == "opted_out"      # taking the number off does not lift it
    assert reg.handle_inbound("t1", FROM_B, TO, "START") is None
    assert check(reg, frm=FROM_B).allowed                    # their START to another number of the campaign does
    assert reg.handle_inbound("t2", FROM_B, TO, "STOP") is None  # another tenant cannot opt anyone out of ours
    assert check(reg, frm=FROM_B).allowed


def test_a_stop_kept_against_one_number_only_still_holds_for_every_number_of_its_campaign():
    reg = world()
    reg.link_number("t1", "c1", FROM_B)
    reg.opt_outs.add(("t1", FROM, TO))  # a stop recorded before the campaign was kept with it
    assert check(reg, frm=FROM_B).reason == "opted_out"


def test_a_stop_to_one_campaign_leaves_another_campaign_of_the_brand_alone():
    reg = world()
    reg.add_campaign(Campaign("t1", "c2", "b1", "billing", False, "Stopped.", "Help.", status=Status.APPROVED))
    reg.link_number("t1", "c2", FROM_B)
    reg.record_opt_in("t1", "c2", TO, NOON_UTC)
    reg.handle_inbound("t1", FROM, TO, "STOP")
    assert check(reg).reason == "opted_out"
    assert check(reg, frm=FROM_B).allowed


def test_no_recorded_opt_in_blocks_the_send():
    assert check(world(opt_in=False)).reason == "no_opt_in"


def test_marketing_obeys_the_recipients_own_clock_and_non_marketing_does_not():
    reg = world(marketing=True)
    assert check(reg, tz="America/Chicago").reason == "quiet_hours"      # 6 a.m. there
    assert check(reg, tz="Asia/Manila").allowed                          # 8 p.m. there
    late = NOON_UTC.replace(hour=3)                                      # 9 p.m. Chicago the evening before
    assert check(reg, now=late, tz="America/Chicago").reason == "quiet_hours"
    assert check(reg, now=NOON_UTC.replace(hour=2, minute=59), tz="America/Chicago").allowed    # 8:59 p.m. Chicago
    assert check(reg, now=NOON_UTC.replace(hour=14), tz="America/Chicago").allowed              # 8 a.m. Chicago, the first allowed minute
    assert check(world(marketing=False), tz="America/Chicago").allowed
    assert check(reg, tz=None).reason == "no_recipient_time_zone"


def test_the_sole_proprietor_daily_cap_counts_segments_and_a_refused_send_costs_nothing():
    reg = world(brand_type=BrandType.SOLE_PROPRIETOR)
    for _ in range(2):
        reg.record_sent("t1", FROM, TO, 1000, now=NOON_UTC)
    reg.record_sent("t1", FROM, TO, 999, now=NOON_UTC)
    assert check(reg).allowed                                            # 2999 used and one more makes exactly 3000, the cap itself is allowed
    assert check(reg, "a" * 200).reason == "daily_cap"                   # two segments would make 3001
    reg.record_sent("t1", FROM, TO, 1, now=NOON_UTC)
    assert reg.used[("t1", "b1", "2026-12-14")] == 3000
    assert check(reg).reason == "daily_cap"                              # one segment more is 3001
    assert check(reg, now=NOON_UTC + timedelta(days=1)).allowed          # a new UTC day starts at zero


def test_a_standard_brand_has_no_local_cap_until_one_is_configured_from_its_trust_score():
    reg = world(brand_type=BrandType.STANDARD)
    reg.record_sent("t1", FROM, TO, 10**6, now=NOON_UTC)
    assert check(reg).allowed
    capped = world(brand_type=BrandType.STANDARD, cap=5000)
    capped.record_sent("t1", FROM, TO, 4999, now=NOON_UTC)
    assert check(capped).allowed
    capped.record_sent("t1", FROM, TO, 1, now=NOON_UTC)
    assert check(capped).reason == "daily_cap"


def test_non_us_traffic_does_not_use_the_us_cap():
    reg = world(brand_type=BrandType.SOLE_PROPRIETOR)
    reg.record_sent("t1", FROM, "+63" + "917" + "000" + "0000", 50000, now=NOON_UTC)
    assert reg.used == {}


def test_a_sole_proprietor_has_one_campaign_and_other_brands_have_five():
    sole = world(brand_type=BrandType.SOLE_PROPRIETOR)
    with pytest.raises(ComplianceError):
        sole.add_campaign(Campaign("t1", "c2", "b1", "marketing", True, "out", "help"))
    reg = world()
    for i in range(2, 6):
        reg.add_campaign(Campaign("t1", "c%d" % i, "b1", "x", False, "out", "help"))
    with pytest.raises(ComplianceError):
        reg.add_campaign(Campaign("t1", "c6", "b1", "x", False, "out", "help"))


def test_one_tax_id_registers_at_most_five_standard_or_low_volume_brands():
    reg = Registry()
    for i in range(5):
        reg.add_brand(Brand("t%d" % i, "b", BrandType.STANDARD, tax_id="tax-9"))
    with pytest.raises(ComplianceError):
        reg.add_brand(Brand("t9", "b", BrandType.LOW_VOLUME_STANDARD, tax_id="tax-9"))
    reg.add_brand(Brand("t9", "b", BrandType.SOLE_PROPRIETOR))              # a sole proprietor has no tax id and is outside the count


def test_brand_registration_rules():
    reg = Registry()
    with pytest.raises(ComplianceError):
        reg.add_brand(Brand("t1", "b1", BrandType.STANDARD))                # needs a tax id
    with pytest.raises(ComplianceError):
        reg.add_brand(Brand("t1", "b1", BrandType.SOLE_PROPRIETOR, tax_id="x"))
    reg.add_brand(Brand("t1", "b1", BrandType.STANDARD, tax_id="x"))
    with pytest.raises(ComplianceError):
        reg.add_brand(Brand("t1", "b1", BrandType.STANDARD, tax_id="y"))    # same brand id twice


def test_a_campaign_needs_its_opt_out_and_help_replies_and_a_brand_of_the_same_tenant():
    reg = world()
    with pytest.raises(ComplianceError):
        reg.add_campaign(Campaign("t1", "c2", "b1", "x", False, " ", "help"))
    with pytest.raises(ComplianceError):
        reg.add_campaign(Campaign("t2", "c2", "b1", "x", False, "out", "help"))     # t2 does not own b1


def test_a_number_links_to_one_campaign_only_and_only_inside_its_own_tenant():
    reg = world()
    with pytest.raises(ComplianceError):
        reg.link_number("t1", "c1", FROM)
    with pytest.raises(ComplianceError):
        reg.link_number("t2", "c1", FROM_B)


def test_recording_a_send_for_a_number_the_tenant_does_not_own_is_refused():
    with pytest.raises(ComplianceError):
        world().record_sent("t2", FROM, TO, 1, now=NOON_UTC)


@pytest.mark.parametrize("seed", range(30))
def test_property_tenants_never_cross_and_refusals_never_spend_the_cap(seed):
    rng = random.Random(seed)
    reg = Registry()
    tenants = ["t%d" % i for i in range(3)]
    numbers: dict[str, str] = {}
    recipients = ["+1555030%04d" % i for i in range(6)]
    for i, t in enumerate(tenants):
        reg.add_brand(Brand(t, "b", BrandType.SOLE_PROPRIETOR, status=Status.VERIFIED))
        reg.add_campaign(Campaign(t, "c", "b", "care", rng.random() < 0.5, "out", "help", status=Status.APPROVED))
        numbers[t] = "+1555010%04d" % i
        reg.link_number(t, "c", numbers[t])
        for r in recipients:
            if rng.random() < 0.8:
                reg.record_opt_in(t, "c", r, NOON_UTC)
    for _ in range(300):
        t = rng.choice(tenants)
        frm = numbers[rng.choice(tenants)]
        to = rng.choice(recipients)
        now = NOON_UTC + timedelta(hours=rng.randint(0, 40))
        action = rng.random()
        if action < 0.15:
            reg.handle_inbound(t, frm, to, rng.choice(["STOP", "START", "HELP", "hello", "stop now"]))
            continue
        before = dict(reg.used)
        text = "x" * rng.choice([5, 170, 400])
        d = reg.check_send(t, frm, to, text, now=now, recipient_tz=rng.choice(["America/Chicago", "Asia/Manila", None]))
        if frm != numbers[t]:
            assert not d.allowed and d.reason == "number_not_owned"
        assert reg.used == before                              # checking never spends the cap
        if d.allowed:
            assert (t, frm, to) not in reg.opt_outs and (t, "c", to) in reg.opt_ins
            reg.record_sent(t, frm, to, d.segments, now=now)
    for (tenant, brand, _day), used in reg.used.items():
        assert used > 0 and brand == "b" and tenant in tenants


@pytest.mark.parametrize("words, asks", [
    ("Stop please", True), ("Please STOP texting me", True), ("unsubscribe me", True), ("I want to cancel", True), ("opt-out", True),
    ("Don\u2019t text me again", True), ("do not message this number", True), ("remove me from your list", True),
    ("Please do not text me anymore", True), ("no more messages please", True), ("take me off your list", True), ("wrong number", True),
    ("Not interested, thanks", True), ("leave me alone", True), ("lose my number", True), ("No more of these texts", True), ("please delete my number", True),
    ("Can I take the table by the window?", False), ("No more questions, see you then", False), ("Is this the number to text?", False),
    ("Can I pick it up at 5?", False), ("HELP", False), ("Thanks, see you at the weekend", False), ("We are unstoppable", False),
])
def test_words_that_may_ask_to_stop_are_picked_out_whole(words, asks):
    assert may_ask_to_stop(words) is asks
