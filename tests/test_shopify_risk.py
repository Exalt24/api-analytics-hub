"""Customer profiles and the Shopify Payments disputes read against the stand-in in app/connectors/shopify_admin_fake.py (written from docs/vendor-contract/shopify and from the answers one real
development store gave on 2026-12-10), read through the repo's own ShopifyConnector.

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * a profile holds exact integer minor units and counts, and no email, name or address is ever asked for;
  * the risk flag: a chargeback or an order Shopify says to cancel is HIGH, an inquiry or an order to investigate or a high refund rate over enough orders is REVIEW, each edge of the rate exact;
  * every dispute is accounted for: attributed to the customer who owns its order once, or listed as unattributed, never lost or counted twice;
  * paging to the last page, a cursor that does not advance is refused, a missing scope is the connector's AuthRevoked with Shopify's wording, a throttle is retried a bounded number of times;
  * seeded random worlds: totals match an independent recount, disputes are conserved, and adding a chargeback never lowers a customer's flag.
"""
from __future__ import annotations

import asyncio
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.base import AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.shopify import ShopifyConnector  # noqa: E402
from app.connectors.shopify_admin_fake import SHOP, TOKEN, FakeShopifyAdmin, admin_client  # noqa: E402
from app.orchestration.shopify_risk import (  # noqa: E402
    CUSTOMERS_QUERY, DISPUTES_QUERY, HIGH, LOW, REVIEW, RiskPolicy, parse_dispute, profile_of, read_customer_profiles, read_disputes)


def connector(server: FakeShopifyAdmin, token: str = TOKEN) -> ShopifyConnector:
    return ShopifyConnector(shop_domain=SHOP, access_token=token, client=admin_client(server))


class Sleeps:
    def __init__(self):
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def run(coro):
    return asyncio.run(coro)


def profiles(server, **kw):
    sleeps = Sleeps()

    async def go():
        c = connector(server)
        try:
            return await read_customer_profiles(c, sleep=sleeps, **kw)
        finally:
            await c._client.aclose()

    return run(go()), sleeps


# ------------------------------------------------------------------------------------------- the profile
def test_a_profile_holds_exact_minor_units_counts_and_the_dispute_of_its_own_order():
    with FakeShopifyAdmin() as server:
        c = server.add_customer(lifetime_orders=6, spent="239.97")
        o1 = server.add_order(c, "19.99")
        o2 = server.add_order(c, "100.00", refunded="40.50")
        server.add_order(c, "119.98", recommendation="INVESTIGATE")
        server.add_dispute(o2, type="INQUIRY", amount="100.00")
        read, _ = profiles(server)
        p = read.profiles[0]
        assert (p.customer_id, p.currency, p.lifetime_orders, p.lifetime_spent, p.orders_read, p.orders_truncated) == (c["id"], "USD", 6, 23997, 3, False)
        assert (p.ordered_total, p.refunded_orders, p.refunded_total, p.disputes, p.chargebacks, p.open_disputes, p.disputed_total) == (23997, 1, 4050, 1, 0, 1, 10000)
        assert (p.risky_orders, p.cancel_orders, p.risk) == (1, 0, REVIEW) and read.unattributed == [] and read.disputes_read == 1
        assert isinstance(p.refunded_total, int) and o1["id"] != o2["id"]


def test_a_zero_decimal_currency_is_not_scaled_by_a_hundred():
    with FakeShopifyAdmin(currency="JPY") as server:
        c = server.add_customer(spent="1500")
        server.add_order(c, "1500")
        read, _ = profiles(server)
        assert read.profiles[0].lifetime_spent == 1500 and read.profiles[0].ordered_total == 1500


def test_no_personal_field_is_ever_asked_for():
    for query in (CUSTOMERS_QUERY, DISPUTES_QUERY):
        for word in ("email", "firstName", "lastName", "phone", "address", "displayName"):
            assert word not in query


@pytest.mark.parametrize("orders,expected", [
    ([("50.00", "0.00", "NONE")] * 3, LOW),
    ([("50.00", "0.00", "ACCEPT")] * 3, LOW),
    ([("50.00", "10.00", "NONE"), ("50.00", "0.00", "NONE"), ("50.00", "0.00", "NONE")], REVIEW),            # 1 of 3 is 33 percent, over the 30 line
    ([("50.00", "10.00", "NONE"), ("50.00", "10.00", "NONE")], LOW),                                           # 2 of 2, but under the 3 order minimum
    ([("50.00", "10.00", "NONE")] * 3 + [("50.00", "0.00", "NONE")] * 7, REVIEW),                              # exactly 3 of 10 is 30 percent
    ([("50.00", "10.00", "NONE")] * 2 + [("50.00", "0.00", "NONE")] * 8, LOW),                                 # 2 of 10 is 20
    ([("50.00", "0.00", "INVESTIGATE")] + [("50.00", "0.00", "NONE")] * 2, REVIEW),
    ([("50.00", "0.00", "CANCEL")] + [("50.00", "0.00", "NONE")] * 2, HIGH),
    ([("50.00", "0.00", "investigate")] * 1, REVIEW),
    ([("50.00", "0.00", "SOMETHING_NEW")] * 3, LOW),
])
def test_the_risk_flag_from_orders(orders, expected):
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        for total, refunded, rec in orders:
            server.add_order(c, total, refunded, rec)
        read, _ = profiles(server)
        assert read.profiles[0].risk == expected


@pytest.mark.parametrize("kind,expected", [("CHARGEBACK", HIGH), ("chargeback", HIGH), ("INQUIRY", REVIEW), ("", REVIEW)])
def test_the_risk_flag_from_a_dispute(kind, expected):
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        o = server.add_order(c)
        server.add_dispute(o, type=kind)
        p = profiles(server)[0].profiles[0]
        assert p.risk == expected and p.reasons


def test_a_resolved_dispute_is_not_open_and_a_chargeback_is_counted_as_one():
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        o = server.add_order(c)
        server.add_dispute(o, status="LOST", finalized="2026-12-01T00:00:00Z")
        server.add_dispute(o, type="INQUIRY")
        p = profiles(server)[0].profiles[0]
        assert (p.disputes, p.chargebacks, p.open_disputes) == (2, 1, 1)


def test_the_policy_is_validated_and_a_stricter_rate_changes_the_flag():
    for bad in ({"refund_rate_pct": 0}, {"refund_rate_pct": 101}, {"refund_rate_pct": True}, {"min_orders_for_rate": 0}):
        with pytest.raises(ValueError):
            RiskPolicy(**bad)
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        server.add_order(c, "50.00", "10.00")
        for _ in range(4):
            server.add_order(c)
        assert profiles(server)[0].profiles[0].risk == LOW  # 1 of 5 is 20 percent
        assert profiles(server, policy=RiskPolicy(refund_rate_pct=20))[0].profiles[0].risk == REVIEW


# ------------------------------------------------------------------------------------------- joining disputes
def test_every_dispute_is_attributed_once_or_listed_as_unattributed():
    with FakeShopifyAdmin() as server:
        a, b = server.add_customer(), server.add_customer()
        oa, ob = server.add_order(a), server.add_order(b)
        server.add_dispute(oa)
        server.add_dispute(ob)
        server.add_dispute(ob, type="INQUIRY")
        server.add_dispute(None)  # a dispute with no order
        ghost = {"id": "gid://shopify/Order/1"}  # an order of a customer this read never sees
        server.add_dispute(ghost)
        read, _ = profiles(server)
        by_id = {p.customer_id: p for p in read.profiles}
        assert by_id[a["id"]].disputes == 1 and by_id[b["id"]].disputes == 2
        assert len(read.unattributed) == 2 and read.disputes_read == 5
        assert sum(p.disputes for p in read.profiles) + len(read.unattributed) == read.disputes_read


def test_an_old_order_beyond_the_fifty_newest_leaves_its_dispute_unattributed_and_says_the_orders_were_cut():
    with FakeShopifyAdmin() as server:
        c = server.add_customer(lifetime_orders=60)
        orders = [server.add_order(c, "10.00") for _ in range(60)]
        server.add_dispute(orders[0])  # the oldest order: the 50 newest do not include it
        read, _ = profiles(server)
        p = read.profiles[0]
        assert p.orders_read == 50 and p.orders_truncated is True and p.lifetime_orders == 60
        assert p.disputes == 0 and len(read.unattributed) == 1


def test_a_limit_stops_the_read_and_the_search_query_is_passed_on():
    with FakeShopifyAdmin() as server:
        for _ in range(30):
            server.add_customer()
        read, _ = profiles(server, limit=12, query="orders_count:>0")
        assert len(read.profiles) == 12
        assert [v for op, v in server.queries if op == "CustomerProfiles"][0]["q"] == "orders_count:>0"


def test_customers_and_disputes_are_read_to_the_last_page():
    with FakeShopifyAdmin() as server:
        for _ in range(25):
            c = server.add_customer()
            server.add_order(c)
        for _ in range(120):
            server.add_dispute(None)
        read, _ = profiles(server)
        assert len(read.profiles) == 25 and read.disputes_read == 120
        assert len([1 for op, _ in server.queries if op == "CustomerProfiles"]) == 3 and len([1 for op, _ in server.queries if op == "Disputes"]) == 3


def test_a_cursor_that_does_not_advance_is_refused_not_looped():
    with FakeShopifyAdmin() as server:
        for _ in range(3):
            server.add_customer()
        stuck = {"data": {"customers": {"pageInfo": {"hasNextPage": True, "endCursor": "cur:1"}, "nodes": []}}}
        server.faults.extend([Fault(200, stuck), Fault(200, stuck)])
        with pytest.raises(UpstreamBroken, match="cursor"):
            profiles(server, with_disputes=False)


# ------------------------------------------------------------------------------------------- scopes, throttles, the account path
def test_a_missing_disputes_scope_is_auth_revoked_with_shopifys_wording_and_profiles_still_read_without_it():
    with FakeShopifyAdmin() as server:
        server.scopes.discard("read_shopify_payments_disputes")
        c = server.add_customer()
        server.add_order(c)
        with pytest.raises(AuthRevoked, match="read_shopify_payments_disputes"):
            profiles(server)
        read, _ = profiles(server, with_disputes=False)
        assert len(read.profiles) == 1 and read.disputes_read == 0


def test_the_account_path_needs_its_own_scope_and_a_shop_without_payments_answers_an_empty_list():
    with FakeShopifyAdmin() as server:
        o = None
        server.add_dispute(o)

        async def go(via):
            c = connector(server)
            try:
                return await read_disputes(c, via=via)
            finally:
                await c._client.aclose()

        with pytest.raises(AuthRevoked, match="read_shopify_payments"):
            run(go("account"))
        assert len(run(go("top_level"))) == 1
        server.scopes.add("read_shopify_payments")
        assert len(run(go("account"))) == 1
        server.has_payments_account = False
        assert run(go("account")) == [] and len(run(go("top_level"))) == 1
        with pytest.raises(ValueError):
            run(go("nonsense"))


def test_a_throttle_is_retried_with_a_wait_and_given_up_after_the_bound():
    with FakeShopifyAdmin() as server:
        server.add_customer()
        server.throttle(2)
        read, sleeps = profiles(server, with_disputes=False)
        assert len(read.profiles) == 1 and sleeps.calls == [1.0, 2.0]
        server.throttle(10)
        with pytest.raises(RateLimited):
            profiles(server, with_disputes=False, retries=2)


def test_a_bad_token_is_auth_expired_and_a_malformed_dispute_is_refused():
    from app.connectors.base import AuthExpired
    with FakeShopifyAdmin() as server:
        async def go():
            c = connector(server, token="wrong")
            try:
                return await read_disputes(c)
            finally:
                await c._client.aclose()

        with pytest.raises(AuthExpired):
            run(go())
    for bad in ({}, {"id": "d1"}, {"id": "d1", "amount": {"amount": "-5", "currencyCode": "USD"}}, {"id": "d1", "amount": {"amount": "5"}}):
        with pytest.raises(UpstreamBroken):
            parse_dispute(bad)
    with pytest.raises(UpstreamBroken):
        profile_of({"id": "c1", "numberOfOrders": "x", "amountSpent": {"amount": "1", "currencyCode": "USD"}}, [], RiskPolicy())


# ------------------------------------------------------------------------------------------- seeded random worlds
LEVEL = {LOW: 0, REVIEW: 1, HIGH: 2}


@pytest.mark.parametrize("seed", range(40))
def test_random_worlds_match_an_independent_recount_conserve_disputes_and_never_lower_a_flag_for_a_chargeback(seed):
    rng = random.Random(seed)
    with FakeShopifyAdmin(currency=rng.choice(["USD", "JPY"])) as server:
        jpy = server.currency == "JPY"
        owners: dict[str, dict] = {}
        all_orders = []
        for _ in range(rng.randint(1, 14)):
            c = server.add_customer(spent="%d" % rng.randint(0, 500) if jpy else "%d.%02d" % (rng.randint(0, 500), rng.randint(0, 99)))
            for _ in range(rng.choice([0, 1, 3, 6, 55])):
                total = "%d" % rng.randint(1, 900) if jpy else "%d.%02d" % (rng.randint(1, 300), rng.randint(0, 99))
                refunded = rng.choice(["0", "0", "1"]) if jpy else rng.choice(["0.00", "0.00", "5.05"])
                o = server.add_order(c, total, refunded, rng.choice(["NONE", "NONE", "ACCEPT", "INVESTIGATE", "CANCEL"]))
                owners[o["id"]] = c
                all_orders.append(o)
        for _ in range(rng.randint(0, 25)):
            server.add_dispute(rng.choice(all_orders) if all_orders and rng.random() < 0.85 else None, type=rng.choice(["CHARGEBACK", "INQUIRY"]))
        for _ in range(rng.randint(0, 3)):
            server.throttle(1)
        read, _ = profiles(server, page_size=rng.choice([3, 10, 50]), retries=5)
        assert len(read.profiles) == len(server.customers)
        exp = 1 if jpy else 100
        for p, c in zip(read.profiles, server.customers):
            newest = c["orders"][:50]
            assert p.customer_id == c["id"] and p.orders_read == len(newest) and p.orders_truncated == (len(c["orders"]) > 50)
            assert p.ordered_total == sum(round(float(o["total"]) * exp) for o in newest)
            assert p.refunded_total == sum(round(float(o["refunded"]) * exp) for o in newest)
            assert p.refunded_orders == sum(1 for o in newest if float(o["refunded"]) > 0)
            assert p.lifetime_spent == round(float(c["spent"]) * exp) and p.cancel_orders == sum(1 for o in newest if o["recommendation"] == "CANCEL")
            assert p.risk == HIGH or not (p.chargebacks or p.cancel_orders)
        assert sum(p.disputes for p in read.profiles) + len(read.unattributed) == read.disputes_read == len(server.disputes)
        seen_ids = [d.id for d in read.unattributed]
        assert len(seen_ids) == len(set(seen_ids))
        # adding a chargeback to a customer's newest order never lowers its flag
        target = next((c for c in server.customers if c["orders"]), None)
        if target:
            before = {p.customer_id: p.risk for p in read.profiles}
            server.add_dispute(target["orders"][0], type="CHARGEBACK")
            after = {p.customer_id: p for p in profiles(server, page_size=10, retries=5)[0].profiles}
            assert all(LEVEL[after[cid].risk] >= LEVEL[r] for cid, r in before.items()) and after[target["id"]].risk == HIGH


# ------------------------------------------------------------------------------------------- the reasons, exactly, and the edges the guards pinned late
def test_a_chargeback_gives_one_reason_and_an_inquiry_gives_its_own_chargeback_reasons_exact():
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        o = server.add_order(c)
        server.add_dispute(o, type="CHARGEBACK")
        assert profiles(server)[0].profiles[0].reasons == ("1 chargeback",)
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        o = server.add_order(c)
        server.add_dispute(o, type="INQUIRY")
        assert profiles(server)[0].profiles[0].reasons == ("1 dispute still an inquiry",)


def test_a_cancel_recommendation_and_an_investigate_one_are_named_apart_exact_reasons():
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        server.add_order(c, recommendation="CANCEL")
        p = profiles(server)[0].profiles[0]
        assert p.risk == HIGH and p.reasons == ("1 order Shopify's risk summary says to cancel",) and (p.risky_orders, p.cancel_orders) == (1, 1)
    with FakeShopifyAdmin() as server:
        c = server.add_customer()
        server.add_order(c, recommendation="CANCEL")
        server.add_order(c, recommendation="INVESTIGATE")
        p = profiles(server)[0].profiles[0]
        assert p.reasons == ("1 order Shopify's risk summary says to cancel", "1 order to investigate") and (p.risky_orders, p.cancel_orders) == (2, 1)


def test_an_order_listed_under_two_customers_gives_its_dispute_to_the_first_only_dispute_attributed_once():
    with FakeShopifyAdmin() as server:
        a, b = server.add_customer(), server.add_customer()
        o = server.add_order(a)
        b["orders"].insert(0, o)  # a merged customer: the same order shows under both
        server.add_dispute(o, type="CHARGEBACK")
        read, _ = profiles(server)
        assert sorted(p.chargebacks for p in read.profiles) == [0, 1] and read.unattributed == []


def test_an_order_in_another_currency_than_the_customers_total_is_refused_two_currencies():
    node = {"id": "gid://shopify/Customer/1", "numberOfOrders": "1", "amountSpent": {"amount": "10.00", "currencyCode": "USD"},
            "orders": {"pageInfo": {"hasNextPage": False}, "nodes": [{"id": "gid://shopify/Order/1", "totalPriceSet": {"shopMoney": {"amount": "5.00", "currencyCode": "EUR"}},
                                                                        "totalRefundedSet": {"shopMoney": {"amount": "0.00", "currencyCode": "EUR"}}, "risk": {"recommendation": "NONE"}}]}}
    with pytest.raises(UpstreamBroken, match="two currencies"):
        profile_of(node, [], RiskPolicy())
