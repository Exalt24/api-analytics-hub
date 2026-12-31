"""Faults met when something outside the hub fails or is late, found in review round 20: a lost answer from the ad account, one file the receipt reader fails on."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone

import pytest

from automations_world import World, free_port
from app.automations import ads
from app.connectors import dropbox_fake, meta_ads_write_fake, textract_fake

DSN = os.environ.get("ANALYTICS_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="ANALYTICS_TEST_DSN is not set")

POLICY = {"min_spend": 2000, "dead_spend": 3000, "budget_ceiling": 20000}


def connect(world, tool, fields):
    answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": fields})
    assert answer.status_code == 201, (tool, answer.text)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, free_port())
    made.start(tmp_path_factory.mktemp("app") / "app.log")
    connect(made, "meta_ads", {"access_token": meta_ads_write_fake.TOKEN, "ad_account_id": "1234567"})
    yield made
    made.stop()


def new_campaign(world, name):
    return world.call("POST", "/api/ads/campaigns", json={"name": name, "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}).json()["campaign_id"]


def winning_sets(world, campaign, *names):
    sets = [world.ads.add_adset(campaign, daily_budget=1000, name=n) for n in names]
    for adset in sets:
        ad = world.ads.add_ad(adset)
        for back in range(1, 8):
            world.ads.add_insight(ad, (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat(), "10.00", purchases="2", value="60.00")
    return sets


def plan(world):
    return world.call("POST", "/api/ads/plans", key="operator", json={"policy": POLICY}).json()


def apply(world, made):
    return world.call("POST", "/api/ads/plans/%s/apply" % made["id"], json={"confirm": True}).json()


def test_a_second_plan_of_the_day_does_not_raise_a_raised_ad_set_again(world):
    sets = winning_sets(world, new_campaign(world, "Spring"), "Set A", "Set B")
    budgets = lambda: [world.ads.adsets[s]["daily_budget"] for s in sets]
    first = plan(world)
    world.ads.lose_answers = 1
    assert [w["outcome"] for w in apply(world, first)["writes"]] == ["UNKNOWN", "APPLIED"]
    assert budgets() == [1200, 1200]
    second = plan(world)
    assert [a for a in second["actions"] if a["kind"] == "SCALE_ADSET"] == []
    assert sorted(n for n in second["notes"] if n.startswith(ads.RAISED)) == [
        "Raised already: ad set %s was raised already for these days, so it is not raised again." % n for n in ("Set A", "Set B")]
    apply(world, second)
    assert budgets() == [1200, 1200]
    # the write whose answer was lost is now written down as made
    state = world.call("GET", "/api/ads").json()
    assert [w["outcome"] for w in state["writes"] if w["object_id"] == sets[0]][0] == "ALREADY"


def test_applying_passes_over_a_raise_another_plan_made(world):
    made = plan(world)
    assert made["actions"] == []
    winning_sets(world, new_campaign(world, "Summer"), "Set C")
    made = plan(world)
    [action] = [a for a in made["actions"] if a["kind"] == "SCALE_ADSET"]
    world.rows("insert into ad_write (tenant_id, key, kind, object_id, before, after, outcome, detail, actor) values (%s, %s, 'SCALE_ADSET', %s, '1000', '1200', 'APPLIED', '', 'other') returning 1",
               world.tenant, action["key"], action["object_id"])
    done = apply(world, made)
    assert done["writes"] == [] and done["skipped"] == [action["key"]]
    assert world.ads.adsets[action["object_id"]]["daily_budget"] == 1000


def test_a_resume_whose_answer_is_lost_is_read_back(world):
    campaign = new_campaign(world, "Autumn")
    world.ads.lose_answers = 1
    answer = world.call("POST", "/api/ads/objects/%s/status" % campaign, json={"status": "ACTIVE", "confirm": True})
    assert answer.status_code == 200, answer.text
    state = world.call("GET", "/api/ads").json()
    assert {c["id"]: c["status"] for c in state["campaigns"]}[campaign] == "ACTIVE"


def test_a_change_that_cannot_be_told_is_not_shown_as_the_old_state():
    held = {"campaigns": [{"id": "1", "name": "Spring", "status": "PAUSED", "effective_status": "PAUSED", "spend_cap": "5000"}]}
    lost = [{"kind": "SET_STATUS", "object_id": "1", "after": "ACTIVE", "detail": "", "outcome": "UNKNOWN"},
            {"kind": "SPEND_CAP", "object_id": "1", "after": "9000", "detail": "", "outcome": "UNKNOWN"}]
    [shown] = ads._campaigns(held, lost)
    assert shown["status"] == "UNKNOWN" and shown["cap_unknown"] is True and shown["spend_cap"] == "5000"
    [again] = ads._campaigns(held, lost + [{"kind": "SPEND_CAP", "object_id": "1", "after": "7000", "detail": "", "outcome": "APPLIED"}])
    assert again["spend_cap"] == "7000" and "cap_unknown" not in again


def test_a_file_the_reader_fails_on_does_not_keep_the_later_ones_unread(world):
    connect(world, "textract", {"access_key": textract_fake.ACCESS_KEY, "secret_key": textract_fake.SECRET_KEY, "region": textract_fake.REGION})
    connect(world, "dropbox", {"access_token": dropbox_fake.TOKEN, "app_secret": dropbox_fake.APP_SECRET, "inbox_folder": "/receipts/inbox",
                               "filed_folder": "/receipts/filed", "share_links": "yes"})
    bad, good = b"\x89PNG-the-reader-fails", b"\x89PNG-read-anyway"
    for image in (bad, good):
        world.textract.load(image, [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "30.00"), ("TAX", "3.00"), ("TOTAL", "33.00"))])
    world.textract.broken.add(hashlib.sha256(bad).hexdigest())
    world.dropbox.put("/receipts/inbox/0-broken.png", bad)
    world.dropbox.put("/receipts/inbox/1-good.png", good)
    body = world.call("POST", "/api/receipts/inbox", key="operator").json()
    assert body["read"] == 1 and "0-broken.png" in body["problem"], body
    world.textract.broken.clear()
    after = world.call("POST", "/api/receipts/inbox", key="operator").json()
    assert after["read"] == 1 and after["already_read"] == 0 and "problem" not in after, after
    assert len(world.call("GET", "/api/receipts").json()["receipts"]) == 2


def adsets_raised(made):
    return [a for a in made["actions"] if a["kind"] == "SCALE_ADSET"]


def test_a_later_try_that_meta_does_not_answer_keeps_the_lost_raise_in_mind(world):
    [adset] = winning_sets(world, new_campaign(world, "Winter"), "Set D")
    first = plan(world)
    world.ads.lose_answers = 1
    apply(world, first)
    assert world.ads.adsets[adset]["daily_budget"] == 1200
    # a limit too long to wait out, so this try gives up without writing
    world.ads.throttle(1, minutes=600)
    again = apply(world, first)
    assert [w["outcome"] for w in again["writes"]] == ["DEFERRED"]
    assert again["problems"] == ["Changing the daily budget of ad set Set D may already have happened on an earlier try, and Meta did not answer this time. Make a new plan to see."]
    assert [a for a in adsets_raised(plan(world)) if a["object_id"] == adset] == []
    assert world.ads.adsets[adset]["daily_budget"] == 1200


def test_a_raise_is_written_down_before_meta_is_asked_so_a_stopped_server_does_not_raise_twice(world):
    [adset] = winning_sets(world, new_campaign(world, "Monsoon"), "Set E")
    apply(world, plan(world))
    outcomes = world.rows("select outcome from ad_write where object_id = %s order by id", adset)
    assert [o for (o,) in outcomes] == ["SENDING", "APPLIED"]
    shown = [w["outcome"] for w in world.call("GET", "/api/ads").json()["writes"] if w["object_id"] == adset]
    assert shown == ["APPLIED"], "the note before the call is not listed beside its answer"
    # the server stopped between the write and its answer: only the note before the call is left
    world.rows("delete from ad_write where object_id = %s and outcome = 'APPLIED' returning 1", adset)
    assert [w["outcome"] for w in world.call("GET", "/api/ads").json()["writes"] if w["object_id"] == adset] == ["UNKNOWN"]
    assert [a for a in adsets_raised(plan(world)) if a["object_id"] == adset] == []


def test_a_receipt_a_person_removed_stays_removed_while_another_file_keeps_failing(world):
    bad, keep = b"\x89PNG-fails-every-time", b"\x89PNG-to-be-removed"
    world.textract.load(keep, [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "10.00"), ("TAX", "1.00"), ("TOTAL", "11.00"))])
    world.textract.broken.add(hashlib.sha256(bad).hexdigest())
    world.dropbox.put("/receipts/inbox/2-broken.png", bad)
    world.dropbox.put("/receipts/inbox/3-mine.png", keep)
    assert "2-broken.png" in world.call("POST", "/api/receipts/inbox", key="operator").json()["problem"]
    listed = lambda: world.call("GET", "/api/receipts").json()["receipts"]
    [mine] = [r for r in listed() if r["name"] == "3-mine.png"]
    assert world.call("POST", "/api/receipts/%s/remove" % mine["id"], key="operator").status_code == 200
    body = world.call("POST", "/api/receipts/inbox", key="operator").json()
    assert body["read"] == 0 and "2-broken.png" in body["problem"], body
    assert "3-mine.png" not in [r["name"] for r in listed()]
    world.textract.broken.clear()
