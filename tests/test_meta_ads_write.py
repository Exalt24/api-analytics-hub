"""The Marketing API write client against the stand-in server in app/connectors/meta_ads_write_fake.py (written from docs/vendor-contract/meta-marketing).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * a campaign is created PAUSED and capped, and a create with no real spend cap is refused before any request; activating is a flag the caller must set;
  * `ensure_campaign` makes one campaign per name, also after a lost answer, and finds it on a later page of the listing;
  * pausing a campaign gives its ad sets the effective status CAMPAIGN_PAUSED; an update is only a success when the answer says `success: true`;
  * a throttle (codes 4, 17, 32, 613) waits `estimated_time_to_regain_access` minutes, a longer wait is handed back without sleeping, and the throttled request was not applied;
  * an invalid token (190) is an AuthError, an invalid parameter (100) is an ApiError with Meta's message, neither retried;
  * `scaled_budget` never exceeds the ceiling, never moves more than the allowed step, rounds down, and refuses a step it cannot honour rather than clipping it.
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.meta_ads_write_fake import NO_SPEND_CAP, TOKEN, FakeMetaWrites  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.meta_ads_write import GuardRefused, MetaAdsWriter, error_code, scaled_budget  # noqa: E402

ACCOUNT = "1234567"


def make(server: FakeMetaWrites, **kw):
    slept: list[float] = []
    client = MetaAdsWriter(kw.pop("token", TOKEN), server.url, sleep=slept.append, **kw)
    return client, slept


def test_a_campaign_is_created_paused_with_its_cap_and_the_required_special_ad_categories():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "Winners Dec", "OUTCOME_SALES", spend_cap=500000)
        assert server.campaigns[cid]["status"] == "PAUSED" and server.campaigns[cid]["spend_cap"] == 500000
        sent = server.requests[0]
        assert sent.method == "POST" and sent.path == "/v26.0/act_1234567/campaigns"
        body = sent.body.decode()
        assert "special_ad_categories=%5B%5D" in body and "status=PAUSED" in body and "spend_cap=500000" in body


def test_activating_is_a_flag_the_caller_must_set():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "Live", "OUTCOME_SALES", spend_cap=100000, activate=True)
        assert server.campaigns[cid]["status"] == "ACTIVE"


@pytest.mark.parametrize("cap", [0, -5, None, True, NO_SPEND_CAP, "1000", 10.5])
def test_a_create_without_a_real_spend_cap_is_refused_before_any_request(cap):
    with FakeMetaWrites() as server:
        client, _ = make(server)
        with pytest.raises(GuardRefused):
            client.create_campaign(ACCOUNT, "x", "OUTCOME_SALES", spend_cap=cap)  # type: ignore[arg-type]
        assert server.requests == []


def test_pausing_a_campaign_pauses_what_is_under_it_and_resuming_restores_it():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000, activate=True)
        sid = server.add_adset(cid)
        assert server.effective_status(sid) == "ACTIVE"
        client.pause(cid)
        assert server.effective_status(sid) == "CAMPAIGN_PAUSED"
        client.set_status(cid, "ACTIVE")
        assert server.effective_status(sid) == "ACTIVE"
        with pytest.raises(ValueError):
            client.set_status(cid, "DELETED")


def test_an_update_is_a_success_only_when_the_answer_says_success_true():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        server.faults.append(Fault(200, {"success": False}))
        with pytest.raises(ApiError) as err:
            client.pause(cid)
        assert "not confirmed" in err.value.messages[0]
        server.faults.append(Fault(200, {}))
        with pytest.raises(ApiError):
            client.set_spend_cap(cid, 200000)


def test_set_and_remove_a_spend_cap():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        client.set_spend_cap(cid, 250000)
        assert server.campaigns[cid]["spend_cap"] == 250000
        client.remove_spend_cap(cid)
        assert server.campaigns[cid]["spend_cap"] == NO_SPEND_CAP == 922337203685478
        for bad in (0, -1, NO_SPEND_CAP, 1.5):
            with pytest.raises(GuardRefused):
                client.set_spend_cap(cid, bad)  # type: ignore[arg-type]


def test_ensure_campaign_makes_one_per_name_and_finds_it_on_a_later_page():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        for i in range(230):
            client.create_campaign(ACCOUNT, "bulk-%03d" % i, "OUTCOME_SALES", spend_cap=100000)
        server.requests.clear()
        cid, created = client.ensure_campaign(ACCOUNT, "bulk-229", "OUTCOME_SALES", spend_cap=100000)
        assert created is False and server.campaigns[cid]["name"] == "bulk-229"
        assert [r.query.get("after") for r in server.requests] == [None, "100", "200"]
        new, created = client.ensure_campaign(ACCOUNT, "brand-new", "OUTCOME_SALES", spend_cap=100000)
        assert created is True and len(server.campaigns) == 231 and new in server.campaigns


def test_a_create_is_never_resent_after_a_5xx_or_a_lost_answer_and_ensure_finds_what_was_made():
    with FakeMetaWrites() as server:
        client, slept = make(server)
        server.faults.append(Fault(503, {"error": {"message": "temporarily down", "code": 2}}))
        with pytest.raises(OutcomeUnknown):
            client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        assert len(server.requests) == 1 and slept == [] and server.campaigns == {}
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.ensure_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        cid, created = client.ensure_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        assert created is False and len(server.campaigns) == 1 and cid in server.campaigns


def test_a_throttle_waits_the_minutes_the_vendor_names_and_the_throttled_create_was_not_applied():
    with FakeMetaWrites() as server:
        server.throttle(1, minutes=2, code=17)
        client, slept = make(server, max_wait=600.0)
        cid = client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        assert slept == [120.0] and len(server.requests) == 2 and list(server.campaigns) == [cid]


@pytest.mark.parametrize("code", [4, 17, 32, 613])
def test_every_documented_throttle_code_is_waited_out(code):
    with FakeMetaWrites() as server:
        server.throttle(1, minutes=1, code=code)
        client, slept = make(server)
        client.find_campaign(ACCOUNT, "none")
        assert slept == [60.0]


def test_a_wait_longer_than_the_cap_is_handed_back_and_never_slept():
    with FakeMetaWrites() as server:
        server.throttle(1, minutes=19)
        client, slept = make(server, max_wait=60.0)
        with pytest.raises(RateLimitedError) as err:
            client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        assert err.value.retry_after == 1140.0 and slept == [] and server.campaigns == {}


def test_a_bad_token_is_an_auth_error_and_an_invalid_parameter_carries_the_vendors_message():
    with FakeMetaWrites() as server:
        bad, slept = make(server, token="wrong")
        with pytest.raises(AuthError) as err:
            bad.pause("1")
        assert slept == [] and len(server.requests) == 1 and "access token" in err.value.messages[0]
        client, _ = make(server)
        with pytest.raises(ApiError) as err2:
            client.pause("999")
        assert err2.value.status == 400 and "does not exist" in err2.value.messages[0] and err2.value.code == 100  # type: ignore[attr-defined]
        assert len(server.requests) == 2


def test_the_token_is_never_in_the_repr_or_the_url_of_a_write():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        assert TOKEN not in repr(client)
        client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000)
        assert TOKEN not in server.requests[0].path and TOKEN in server.requests[0].body.decode()


def test_error_code_reads_a_graph_error_and_nothing_else():
    assert error_code('{"error": {"code": 190, "error_subcode": 460}}') == (190, 460)
    assert error_code('{"error": {"code": "x"}}') == (None, None) and error_code("<html>") == (None, None) and error_code('{"data": []}') == (None, None) and error_code("[]") == (None, None)


# -- the budget guard

def test_scaled_budget_examples():
    assert scaled_budget(1000, 0.2, ceiling=5000) == 1200
    assert scaled_budget(1000, 0.2, ceiling=1100) == 1100
    assert scaled_budget(999, 0.15, ceiling=5000) == 1148  # rounds down, never up
    assert scaled_budget(1000, 0.0, ceiling=1000) == 1000
    with pytest.raises(GuardRefused):
        scaled_budget(1000, 0.5, ceiling=5000)
    with pytest.raises(GuardRefused):
        scaled_budget(1000, 0.1, ceiling=900)
    with pytest.raises(GuardRefused):
        scaled_budget(0, 0.1, ceiling=900)
    with pytest.raises(GuardRefused):
        scaled_budget(1000, -0.1, ceiling=5000)


def test_seeded_random_budgets_keep_the_guard_invariants():
    for seed in range(300):
        rng = random.Random(seed)
        current = rng.randint(1, 10_000_000)
        ceiling = current + rng.randint(-5, 50_000_000) if rng.random() < 0.9 else rng.randint(1, 100)
        step = rng.choice([0.05, 0.1, 0.2, 0.5])
        percent = rng.choice([0.0, step, step / 2, step * 1.5, rng.random()])
        try:
            new = scaled_budget(current, percent, ceiling=ceiling, max_step=step)
        except GuardRefused:
            assert percent > step + 1e-12 or ceiling < current, "refused a legitimate move (seed %d)" % seed
            continue
        assert isinstance(new, int) and current <= new <= ceiling, "outside the ceiling (seed %d)" % seed
        assert new <= current * (1 + step) + 1e-6, "moved more than the step (seed %d)" % seed
        assert new == min(int(current * (1 + percent)), ceiling), "not the rounded down move (seed %d)" % seed


def test_scale_adset_budget_writes_the_new_amount_and_writes_nothing_when_the_ceiling_holds_it():
    with FakeMetaWrites() as server:
        client, _ = make(server)
        cid = client.create_campaign(ACCOUNT, "C", "OUTCOME_SALES", spend_cap=100000, activate=True)
        sid = server.add_adset(cid, 1000)
        assert client.scale_adset_budget(sid, 1000, 0.2, ceiling=5000) == 1200 and server.adsets[sid]["daily_budget"] == 1200
        server.requests.clear()
        assert client.scale_adset_budget(sid, 1200, 0.2, ceiling=1200) == 1200 and server.requests == []
        with pytest.raises(GuardRefused):
            client.scale_adset_budget(sid, 1200, 0.9, ceiling=99999)
        assert server.requests == [] and server.adsets[sid]["daily_budget"] == 1200


def test_seeded_random_worlds_never_make_two_campaigns_of_one_name_whatever_faults_hit():
    for seed in range(25):
        rng = random.Random(seed)
        with FakeMetaWrites() as server:
            client, _ = make(server, max_retries=3)
            names = ["camp-%d" % i for i in range(4)]
            for _ in range(rng.randint(6, 20)):
                roll = rng.random()
                if roll < 0.25:
                    server.faults.append(Fault(rng.choice([500, 503]), {"error": {"message": "down", "code": 2}}))
                elif roll < 0.4:
                    server.lose_answers += 1
                elif roll < 0.55:
                    server.throttle(1, minutes=rng.randint(0, 2) or 1, code=rng.choice([4, 17, 32, 613]))
                name = rng.choice(names)
                for _attempt in range(4):
                    try:
                        client.ensure_campaign(ACCOUNT, name, "OUTCOME_SALES", spend_cap=100000)
                        break
                    except (OutcomeUnknown, ApiError):
                        continue
            made = [c["name"] for c in server.campaigns.values()]
            assert len(made) == len(set(made)), "a campaign name was made twice (seed %d): %s" % (seed, made)
            assert all(c["status"] == "PAUSED" and c["spend_cap"] == 100000 for c in server.campaigns.values())


def test_a_budget_step_is_exact_in_integers_not_a_float_a_unit_short():
    assert scaled_budget(100, 0.15, ceiling=1000) == 115  # 100 * 1.15 is 114.99999999999999 in floats
    for current in range(1, 1500):
        for percent in (1, 5, 7, 10, 15, 20):
            assert scaled_budget(current, percent / 100, ceiling=10 ** 9) == current * (100 + percent) // 100
