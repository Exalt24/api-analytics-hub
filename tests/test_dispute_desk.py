"""The dispute desk (app/orchestration/dispute_desk.py) against disputes built by hand and read through the stand-in in app/connectors/shopify_admin_fake.py.

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * the deadline queue holds only NEEDS_RESPONSE disputes, each once, ranked BAD_DEADLINE, OVERDUE, DUE_SOON, ON_TRACK, NO_DEADLINE, and each edge of the hours is exact (one second late is overdue,
    the soon window is exclusive at its limit, a naive clock is refused);
  * an evidence checklist per documented reason: a bank side reason has nothing of ours to send, an unknown reason gets the general list marked unknown, and a packet splits the list into what the
    order holds and what it lacks without losing or repeating a key. An item is held only when the thing itself was given: a date or a count about a document is noted, and the document is still missing;
  * the stats: win rate over WON against WON, LOST and ACCEPTED in whole percent rounded down, money per currency never mixed, the dispute rate per 1,000 orders, root causes ranked;
  * seeded random worlds: the queue, the counts and the money match an independent recount;
  * a desk read through the connector sees the disputes of the stand-in shop, and a status the saved page does not list is returned, not dropped.
"""
from __future__ import annotations

import asyncio
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.shopify import ShopifyConnector  # noqa: E402
from app.connectors.shopify_admin_fake import SHOP, TOKEN, FakeShopifyAdmin, admin_client  # noqa: E402
from app.orchestration.dispute_desk import (  # noqa: E402
    ACCEPTED, BAD_DEADLINE, DUE_SOON, EVIDENCE, KNOWN_STATUSES, LOST, NEEDS_RESPONSE, NO_DEADLINE, ON_TRACK, OVERDUE, UNDER_REVIEW, WON, OrderFacts, build_desk, deadline_queue,
    dispute_stats, evidence_checklist, evidence_packet, read_desk)
from app.orchestration.shopify_risk import Dispute  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
REASONS = ("BANK_CANNOT_PROCESS", "CREDIT_NOT_PROCESSED", "CUSTOMER_INITIATED", "DEBIT_NOT_AUTHORIZED", "DUPLICATE", "FRAUDULENT", "GENERAL", "INCORRECT_ACCOUNT_DETAILS",
           "INSUFFICIENT_FUNDS", "NONCOMPLIANT", "PRODUCT_NOT_RECEIVED", "PRODUCT_UNACCEPTABLE", "SUBSCRIPTION_CANCELLED", "UNRECOGNIZED")
STATUSES = sorted(KNOWN_STATUSES)


def dispute(n: int = 1, *, status: str = NEEDS_RESPONSE, due: str | None = "2026-12-20T12:00:00Z", reason: str | None = "FRAUDULENT", amount: int = 5000, currency: str = "USD",
            type: str = "CHARGEBACK") -> Dispute:
    return Dispute(id="gid://shopify/ShopifyPaymentsDispute/%d" % n, order_id="gid://shopify/Order/%d" % n, type=type, status=status, amount=amount, currency=currency,
                   initiated_at="2026-11-20T00:00:00Z", evidence_due_by=due, finalized_on=None, reason=reason)


def at(hours: float) -> str:
    return (NOW + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------------------------------ the queue
def test_only_disputes_that_need_a_response_are_queued_each_once_and_in_the_order_of_their_urgency():
    disputes = [dispute(1, due=at(200)), dispute(2, due=at(10)), dispute(3, due=at(-5)), dispute(4, due=None), dispute(5, due="soon-ish"), dispute(6, status=UNDER_REVIEW, due=at(1)),
                dispute(7, status=WON, due=at(-100)), dispute(8, due=at(-50))]
    queue = deadline_queue(disputes, now=NOW)
    assert [(q.dispute.id.rsplit("/", 1)[1], q.bucket, q.hours_left) for q in queue] == [
        ("5", BAD_DEADLINE, None), ("8", OVERDUE, -50), ("3", OVERDUE, -5), ("2", DUE_SOON, 10), ("1", ON_TRACK, 200), ("4", NO_DEADLINE, None)]


@pytest.mark.parametrize("offset_seconds,bucket,hours", [
    (-1, OVERDUE, -1),                 # one second late is overdue, and a late deadline floors to a negative hour
    (0, DUE_SOON, 0),                  # the deadline is this very second: not yet overdue
    (59 * 60, DUE_SOON, 0),            # 59 minutes left is 0 whole hours
    (72 * 3600 - 1, DUE_SOON, 71),     # one second inside the window
    (72 * 3600, ON_TRACK, 72),         # the window is exclusive at its limit
])
def test_each_edge_of_the_hours_and_the_soon_window(offset_seconds, bucket, hours):
    due = (NOW + timedelta(seconds=offset_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (item,) = deadline_queue([dispute(due=due)], now=NOW, soon_hours=72)
    assert (item.bucket, item.hours_left) == (bucket, hours)


def test_a_naive_clock_and_a_bad_window_are_refused_and_an_offset_date_is_read_against_the_clock():
    with pytest.raises(ValueError):
        deadline_queue([dispute()], now=datetime(2026, 12, 13, 12, 0, 0))
    for bad in (0, -3, True, 1.5):
        with pytest.raises(ValueError):
            deadline_queue([dispute()], now=NOW, soon_hours=bad)  # type: ignore[arg-type]
    (item,) = deadline_queue([dispute(due="2026-12-13T20:00:00+08:00")], now=NOW)  # 12:00 UTC: the same moment as NOW
    assert (item.bucket, item.hours_left) == (DUE_SOON, 0)


def test_a_date_with_no_offset_is_read_as_utc_and_a_trailing_lowercase_z_is_accepted():
    (bare,) = deadline_queue([dispute(due="2026-12-14T12:00:00")], now=NOW)  # no offset at all: UTC, so 24 hours away
    (lower,) = deadline_queue([dispute(due="2026-12-14T12:00:00z")], now=NOW)
    assert (bare.bucket, bare.hours_left) == (DUE_SOON, 24) and (lower.bucket, lower.hours_left) == (DUE_SOON, 24)


# ------------------------------------------------------------------------------------------ evidence
def test_every_documented_reason_has_a_list_and_a_bank_side_reason_has_nothing_of_ours_to_send():
    for reason in REASONS:
        lst = evidence_checklist(reason)
        assert lst.known and lst.reason == reason and all(k in EVIDENCE for k in lst.keys) and len(set(lst.keys)) == len(lst.keys)
    for bank in ("BANK_CANNOT_PROCESS", "DEBIT_NOT_AUTHORIZED", "INCORRECT_ACCOUNT_DETAILS", "INSUFFICIENT_FUNDS"):
        assert evidence_checklist(bank).keys == ()
    assert evidence_checklist("product_not_received").keys[:3] == ("order_confirmation", "tracking", "delivery_proof")  # case does not matter


def test_an_unknown_or_missing_reason_gets_the_general_list_marked_unknown_and_shopifys_own_advice_is_kept():
    for odd in ("SOMETHING_NEW", "", None):
        lst = evidence_checklist(odd)
        assert not lst.known and lst.keys == evidence_checklist("GENERAL").keys and lst.contact_customer_first
    assert evidence_checklist("CUSTOMER_INITIATED").contact_customer_first and evidence_checklist("GENERAL").contact_customer_first
    assert not evidence_checklist("FRAUDULENT").contact_customer_first


#: everything a person can type, and nothing the hub follows
TYPED = OrderFacts(ordered_at="2026-11-01", delivered_at="2026-11-05", avs_result="Y", cvv_result="M", customer_ip="203.0.113.9",
                   refunded_total=500, customer_messages=1, policy_url="https://shop.example/policies/refund")


def test_an_item_is_held_only_when_the_thing_itself_was_given():
    p = evidence_packet(dispute(reason="FRAUDULENT"), TYPED)
    assert p.have == ("avs_cvv", "customer_ip")  # the two check results and the address are themselves the evidence
    assert p.missing == ("order_confirmation", "tracking", "delivery_proof", "customer_messages")
    # a date or a count about a document is said as noted, never as the document
    assert p.noted == ("order_confirmation", "delivery_proof", "customer_messages")
    refund = evidence_packet(dispute(reason="CREDIT_NOT_PROCESSED"), TYPED)
    assert refund.have == ("policy_url",)
    assert refund.missing == refund.noted == ("refund_record", "order_confirmation", "customer_messages")


def test_a_delivery_the_carrier_reported_is_held_and_a_typed_date_is_only_noted():
    followed = OrderFacts(tracking_numbers=("1Z999",), delivery_reported="2026-11-05T00:00:00+00:00")
    p = evidence_packet(dispute(reason="FRAUDULENT"), followed)
    assert p.have == ("tracking", "delivery_proof") and p.noted == ()
    typed = evidence_packet(dispute(reason="FRAUDULENT"), OrderFacts(delivered_at="2026-11-05"))
    assert "delivery_proof" in typed.missing and typed.noted == ("delivery_proof",)


def test_a_packet_splits_what_the_order_holds_from_what_it_lacks():
    gap = OrderFacts(tracking_numbers=("1Z999",), avs_result="Y")  # no CVV, no delivery report, no IP
    p = evidence_packet(dispute(reason="FRAUDULENT"), gap)
    assert p.have == ("tracking",) and p.missing == ("order_confirmation", "avs_cvv", "customer_ip", "delivery_proof", "customer_messages") and p.noted == ()
    bank = evidence_packet(dispute(reason="INSUFFICIENT_FUNDS"), TYPED)
    assert bank.have == () and bank.missing == () and bank.noted == ()
    assert not OrderFacts(refunded_total=0).noted("refund_record") and OrderFacts(refunded_total=1).noted("refund_record")
    assert not OrderFacts(refunded_total=1).holds("refund_record")
    for ask in (OrderFacts().holds, OrderFacts().noted):
        with pytest.raises(KeyError):
            ask("made_up")


# ------------------------------------------------------------------------------------------ stats
def test_the_stats_count_exactly_and_never_mix_currencies():
    disputes = [dispute(1, status=WON, amount=10000), dispute(2, status=WON, amount=2500, currency="EUR"), dispute(3, status=LOST, amount=4000), dispute(4, status=ACCEPTED, amount=1000),
                dispute(5, status=NEEDS_RESPONSE, amount=7000, reason="PRODUCT_NOT_RECEIVED"), dispute(6, status=UNDER_REVIEW, amount=300, type="INQUIRY", reason=None),
                dispute(7, status="PREVENTED", amount=999)]
    s = dispute_stats(disputes, orders_in_period=2000)
    assert s.total == 7 and s.by_status == {WON: 2, LOST: 1, ACCEPTED: 1, NEEDS_RESPONSE: 1, UNDER_REVIEW: 1, "PREVENTED": 1}
    assert (s.decided, s.win_rate_pct) == (4, 50)
    assert s.recovered == {"USD": 10000, "EUR": 2500} and s.lost == {"USD": 5000} and s.at_stake == {"USD": 7300}
    assert s.by_type == {"CHARGEBACK": 6, "INQUIRY": 1} and s.by_reason == {"FRAUDULENT": 5, "PRODUCT_NOT_RECEIVED": 1, "UNSPECIFIED": 1}
    assert s.top_reasons == (("FRAUDULENT", 5), ("PRODUCT_NOT_RECEIVED", 1), ("UNSPECIFIED", 1))
    assert s.per_1000_orders == 3  # 7 disputes over 2000 orders is 3.5 per 1,000, rounded down


def test_the_win_rate_rounds_down_says_none_while_nothing_is_decided_and_the_rate_needs_orders():
    assert dispute_stats([dispute(1, status=WON), dispute(2, status=LOST), dispute(3, status=LOST)]).win_rate_pct == 33
    s = dispute_stats([dispute(1, status=NEEDS_RESPONSE), dispute(2, status=UNDER_REVIEW)])
    assert (s.decided, s.win_rate_pct, s.per_1000_orders) == (0, None, None)
    assert dispute_stats([dispute()], orders_in_period=0).per_1000_orders is None and dispute_stats([]).total == 0
    for bad in (-1, True, 2.5):
        with pytest.raises(ValueError):
            dispute_stats([dispute()], orders_in_period=bad)  # type: ignore[arg-type]


def test_a_tie_in_the_root_causes_is_broken_by_name_so_the_order_is_stable():
    # FRAUDULENT is seen first and GENERAL last, so only the name tiebreak (not the order the disputes arrived in) can put DUPLICATE ahead of FRAUDULENT
    s = dispute_stats([dispute(1, reason="FRAUDULENT"), dispute(2, reason="GENERAL"), dispute(3, reason="DUPLICATE"), dispute(4, reason="FRAUDULENT"), dispute(5, reason="DUPLICATE")])
    assert s.top_reasons == (("DUPLICATE", 2), ("FRAUDULENT", 2), ("GENERAL", 1))
    assert dispute_stats(list(reversed([dispute(1, reason="FRAUDULENT"), dispute(2, reason="DUPLICATE")]))).top_reasons == (("DUPLICATE", 1), ("FRAUDULENT", 1))


# ------------------------------------------------------------------------------ random worlds, recounted
@pytest.mark.parametrize("seed", range(40))
def test_random_worlds_match_an_independent_recount(seed):
    rng = random.Random(seed)
    disputes = []
    for n in range(rng.randint(0, 40)):
        due = rng.choice([None, "garbage", at(rng.randint(-400, 400)), at(rng.randint(-3, 3)), "2026-12-14T00:00:00+05:30"])
        disputes.append(dispute(n, status=rng.choice(STATUSES + ["SOMETHING_NEW"]), due=due, reason=rng.choice(list(REASONS) + [None, "ODD"]), amount=rng.randint(0, 99999),
                                currency=rng.choice(["USD", "EUR", "PHP"]), type=rng.choice(["CHARGEBACK", "INQUIRY"])))
    soon = rng.choice([1, 24, 72, 168])
    desk = build_desk(disputes, now=NOW, soon_hours=soon, orders_in_period=rng.choice([None, 0, 500, 10000]))
    # the queue: exactly the NEEDS_RESPONSE disputes, once each, in non-decreasing rank
    want = sorted(d.id for d in disputes if d.status == NEEDS_RESPONSE)
    assert sorted(q.dispute.id for q in desk.queue) == want
    rank = {BAD_DEADLINE: 0, OVERDUE: 1, DUE_SOON: 2, ON_TRACK: 3, NO_DEADLINE: 4}
    assert [rank[q.bucket] for q in desk.queue] == sorted(rank[q.bucket] for q in desk.queue)
    for q in desk.queue:
        if q.bucket in (OVERDUE, DUE_SOON, ON_TRACK):
            from app.orchestration.dispute_desk import _parse_moment
            secs = (_parse_moment(q.dispute.evidence_due_by) - NOW).total_seconds()
            assert q.hours_left == int(secs // 3600) and q.bucket == (OVERDUE if secs < 0 else DUE_SOON if q.hours_left < soon else ON_TRACK)
    # the counts and the money: every dispute lands in each table exactly once, and the three money buckets hold exactly the statuses that belong in them
    s = desk.stats
    assert s.total == len(disputes) == sum(s.by_status.values()) == sum(s.by_type.values()) == sum(s.by_reason.values())
    for name, statuses in (("at_stake", {NEEDS_RESPONSE, UNDER_REVIEW}), ("recovered", {WON}), ("lost", {LOST, ACCEPTED})):
        for cur in ("USD", "EUR", "PHP"):
            assert getattr(s, name).get(cur, 0) == sum(d.amount for d in disputes if d.status in statuses and d.currency == cur)
    won, conceded = sum(d.status == WON for d in disputes), sum(d.status in (LOST, ACCEPTED) for d in disputes)
    assert s.decided == won + conceded and s.win_rate_pct == ((won * 100) // (won + conceded) if won + conceded else None)
    assert [d.id for d in desk.unrecognised] == [d.id for d in disputes if d.status not in KNOWN_STATUSES]


@pytest.mark.parametrize("seed", range(25))
def test_a_packet_never_loses_or_repeats_a_key(seed):
    rng = random.Random(1000 + seed)
    facts = OrderFacts(ordered_at=rng.choice([None, "2026-11-01T00:00:00Z"]), tracking_numbers=rng.choice([(), ("T1",), ("T1", "T2")]), delivered_at=rng.choice([None, "2026-11-04T00:00:00Z"]),
                       delivery_reported=rng.choice([None, "2026-11-04T00:00:00Z"]), avs_result=rng.choice([None, "Y"]), cvv_result=rng.choice([None, "M"]),
                       customer_ip=rng.choice([None, "203.0.113.4"]), refunded_total=rng.choice([0, 100]), customer_messages=rng.choice([0, 3]), policy_url=rng.choice([None, "https://shop.example/p"]))
    for reason in list(REASONS) + [None, "ODD"]:
        p = evidence_packet(dispute(reason=reason), facts)
        keys = evidence_checklist(reason).keys
        assert sorted(p.have + p.missing) == sorted(keys) and not set(p.have) & set(p.missing) and all(facts.holds(k) for k in p.have) and not any(facts.holds(k) for k in p.missing)
        assert set(p.noted) <= set(p.missing) and all(facts.noted(k) for k in p.noted)
        # no document is ever held from facts about it
        assert not {"order_confirmation", "refund_record", "customer_messages"} & set(p.have)


# ------------------------------------------------------------------------------ through the connector
def _desk(server: FakeShopifyAdmin, **kw):
    async def go():
        c = ShopifyConnector(shop_domain=SHOP, access_token=TOKEN, client=admin_client(server))
        try:
            return await read_desk(c, now=NOW, **kw)
        finally:
            await c._client.aclose()
    return asyncio.run(go())


def test_a_desk_read_through_the_connector_sees_the_shops_disputes_and_returns_a_status_it_does_not_know():
    with FakeShopifyAdmin() as server:
        cust = server.add_customer(lifetime_orders=3, spent="300.00")
        o1, o2, o3 = (server.add_order(cust, "100.00") for _ in range(3))
        server.add_dispute(o1, status="NEEDS_RESPONSE", amount="100.00", reason="PRODUCT_NOT_RECEIVED", evidence_due_by=at(30))
        server.add_dispute(o2, status="WON", amount="100.00", reason="FRAUDULENT", evidence_due_by=at(-300), finalized="2026-12-01T00:00:00Z")
        server.add_dispute(o3, status="BRAND_NEW_STATE", amount="100.00", reason="GENERAL", evidence_due_by=at(500))
        desk = _desk(server, orders_in_period=3)
    assert [(q.bucket, q.hours_left, q.dispute.reason) for q in desk.queue] == [(DUE_SOON, 30, "PRODUCT_NOT_RECEIVED")]
    assert desk.stats.total == 3 and desk.stats.recovered == {"USD": 10000} and desk.stats.per_1000_orders == 1000
    assert [d.status for d in desk.unrecognised] == ["BRAND_NEW_STATE"]
