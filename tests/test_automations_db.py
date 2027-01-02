"""Every flow of app/automations/ driven through the running app over HTTP, against real Postgres and the vendor stand-ins (tests/automations_world.py).

The tests run in the order written: the tools are connected first, then each flow. `-s` prints what came out of each one. AUTOMATIONS_PORT fixes the port.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")
pytest.importorskip("uvicorn")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.connectors import clickup_fake, dropbox_fake, klaviyo_fake, meta_ads_write_fake, meta_page_fake, servicem8_fake, textract_fake, track17_fake  # noqa: E402
from app.connectors.jira_fake import EMAIL as JIRA_EMAIL, TOKEN as JIRA_TOKEN, FakeJira  # noqa: E402
from app.connectors.shopify_admin_fake import SHOP  # noqa: E402
from automations_world import SHOPIFY_WEBHOOK_SECRET, World, free_port  # noqa: E402

PNG = b"\x89PNG-receipt-bytes"
TOOL_FIELDS = {
    "track17": {"key": track17_fake.KEY},
    "klaviyo": {"api_key": klaviyo_fake.API_KEY},
    "clickup": {"token": clickup_fake.TOKEN, "list_id": "901", "team_id": "9000"},
    "dropbox": {"access_token": dropbox_fake.TOKEN, "app_secret": dropbox_fake.APP_SECRET, "inbox_folder": "/receipts/inbox", "filed_folder": "/receipts/filed", "share_links": "yes"},
    "textract": {"access_key": textract_fake.ACCESS_KEY, "secret_key": textract_fake.SECRET_KEY, "region": textract_fake.REGION},
    "meta_ads": {"access_token": meta_ads_write_fake.TOKEN, "ad_account_id": "1234567"},
    "meta_page": {"page_token": meta_page_fake.TOKEN, "page_id": meta_page_fake.PAGE_ID, "app_secret": meta_page_fake.APP_SECRET, "verify_token": meta_page_fake.VERIFY_TOKEN},
}


def said(label: str, value) -> None:
    print("  %s: %s" % (label, json.dumps(value, default=str)[:600]))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("app") / "app.log")
    yield made
    made.stop()


@pytest.fixture(scope="module")
def connected(world):
    hooks = {}
    for tool, fields in TOOL_FIELDS.items():
        answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": fields})
        assert answer.status_code == 201, (tool, answer.text)
        hooks[tool] = answer.json()["hook_path"]
    world.track17.webhook_url = world.base + hooks["track17"]
    return hooks


def test_only_an_admin_connects_a_tool_and_a_stored_credential_is_never_given_back(world, connected):
    assert world.call("GET", "/api/tools", key="operator").status_code == 403
    listed = world.call("GET", "/api/tools").json()["tools"]
    assert {t["tool"] for t in listed if t["connected"]} == set(TOOL_FIELDS)
    text = json.dumps(listed)
    assert not [s for s in (clickup_fake.TOKEN, dropbox_fake.APP_SECRET, textract_fake.SECRET_KEY, meta_page_fake.TOKEN) if s in text]
    assert not any(t["connected"] for t in world.call("GET", "/api/tools", key="other").json()["tools"]), "another tenant sees none of them"
    refused = world.call("POST", "/api/tools/clickup", key="other", json={"fields": {"token": "wrong", "list_id": "901"}})
    assert refused.status_code == 422, refused.text
    dead = world.call("POST", "/api/tools/textract", key="other", json={"fields": {**TOOL_FIELDS["textract"], "secret_key": "not-the-secret"}})
    assert dead.status_code in (422, 424), dead.text
    assert [r[0] for r in world.rows("select tool from tool_connection where tenant_id = %s", world.other)] == []
    said("tools", sorted(t["tool"] for t in listed if t["connected"]))


def test_connecting_again_with_the_optional_boxes_empty_keeps_what_was_saved(world, connected):
    """The form opens empty: a new token typed alone used to drop the workspace and the webhook secret, and every ClickUp delivery was then refused."""
    made = set(world.clickup.webhooks)
    fields = {key: value for key, value in TOOL_FIELDS["clickup"].items() if key != "team_id"}
    answer = world.call("POST", "/api/tools/clickup", json={"fields": fields})
    assert answer.status_code == 201 and answer.json()["problem"] is None, answer.text
    assert set(world.clickup.webhooks) == made, "no second webhook"
    assert world.clickup.deliver(next(iter(made)), "taskStatusUpdated", [], task_id="none") == 200, "the stored secret still checks ClickUp's deliveries"
    # nor is a plain setting the tool cannot do without asked for again: the new token alone is enough
    answer = world.call("POST", "/api/tools/clickup", json={"fields": {"token": TOOL_FIELDS["clickup"]["token"]}})
    assert answer.status_code == 201 and answer.json()["problem"] is None, answer.text


def test_a_webhook_clickup_refuses_leaves_the_connection_and_says_so(world, connected, monkeypatch):
    """Connected a second time, the webhook ClickUp already has is kept. In another workspace ClickUp refuses one: the connection stays and says why."""
    def connect(fields):
        answer = world.call("POST", "/api/tools/clickup", json={"fields": fields})
        assert answer.status_code == 201, answer.text
        return next(t["connected"] for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == "clickup")

    made = set(world.clickup.webhooks)
    assert connect(TOOL_FIELDS["clickup"])["problem"] is None
    assert set(world.clickup.webhooks) == made and len(made) == 1, "no second webhook"

    monkeypatch.setattr(world.clickup, "_create_webhook", lambda team_id, body: world.clickup._error(400, "Specified URL not allowed", "WEBHOOK_001"))
    refused = connect({**TOOL_FIELDS["clickup"], "team_id": "9001"})
    assert "Specified URL not allowed" in refused["problem"]
    said("clickup", refused["problem"])
    monkeypatch.undo()
    # back in the first workspace a webhook is registered again, since the refused connection holds none
    assert connect(TOOL_FIELDS["clickup"])["problem"] is None
    for stale in made:
        del world.clickup.webhooks[stale]


def shopify_delivery(world, topic: str, body: dict, webhook_id: str) -> httpx.Response:
    raw = json.dumps(body).encode()
    signature = base64.b64encode(hmac.new(SHOPIFY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    headers = {"X-Shopify-Topic": topic, "X-Shopify-Shop-Domain": SHOP, "X-Shopify-Webhook-Id": webhook_id, "X-Shopify-Hmac-Sha256": signature, "Content-Type": "application/json"}
    return httpx.post(world.base + "/api/webhooks/shopify", content=raw, headers=headers, timeout=30)


def shipments(world, key="operator") -> dict:
    return {s["order_id"]: s for s in world.call("GET", "/api/shipments", key=key).json()["shipments"]}


def test_a_shopify_fulfillment_is_registered_told_and_tasked_and_both_webhooks_keep_it_current(world, connected):
    number = "RR123456785CN"
    fulfillment = {"order_id": 5001, "status": "success", "tracking_number": number, "email": "buyer@example.test", "line_items": [{"title": "Mug"}], "created_at": "2026-12-20T10:00:00Z"}
    assert shopify_delivery(world, "fulfillments/create", fulfillment, "w-ful-1").json() == {"result": "received"}
    order = world.until(lambda: shipments(world).get("5001", {}).get("task_id") and shipments(world)["5001"])
    assert order["status"] == "tracking" and order["customer_told"] and order["tracking_number"] == number
    said("after the fulfillment", order)

    world.track17.set_status(number, "Delivered", "Delivered_Other")
    assert world.track17.push(number) == 200
    order = shipments(world)["5001"]
    assert order["status"] == "delivered" and order["delivered_at"]

    (hook_id,) = world.clickup.webhooks
    assert world.clickup.deliver(hook_id, "taskStatusUpdated", [{"field": "status", "after": {"status": "complete"}}], task_id=order["task_id"]) == 200
    assert shipments(world)["5001"]["task_status"] == "complete"
    said("after both webhooks", shipments(world)["5001"])

    assert world.clickup.deliver(hook_id, "taskStatusUpdated", [], task_id=order["task_id"], secret="not-the-secret") == 401
    assert world.track17.push(number, signature="0" * 64) == 401
    assert shipments(world, key="other") == {}

    typed = world.call("POST", "/api/shipments", key="operator", json={"order_id": "5002", "tracking_number": "RR000000005CN"})
    assert typed.status_code == 200 and typed.json()["status"] == "tracking", typed.text
    assert world.call("POST", "/api/shipments", key="operator", json={"order_id": "5002", "tracking_number": "RR000000005CN"}).json()["status"] == "unchanged"
    assert world.call("POST", "/api/shipments", key="viewer", json={"order_id": "5003", "tracking_number": "RR000000005CN"}).status_code == 403


def test_a_number_taken_off_a_fulfillment_is_not_followed_and_is_followed_again_when_listed(world, connected):
    first, second = "RR555555555CN", "RR666666666CN"
    body = {"id": 7301, "order_id": 5301, "name": "#5301.1", "status": "success", "tracking_number": first, "tracking_numbers": [first, second],
            "email": "two@example.test", "created_at": "2026-12-20T10:00:00Z", "updated_at": "2026-12-20T10:00:00Z"}
    assert shopify_delivery(world, "fulfillments/create", body, "w-drop-1").status_code == 200
    world.until(lambda: shipments(world).get("#5301 box 2", {}).get("task_id"))
    one = {**body, "tracking_numbers": [first], "updated_at": "2026-12-20T11:00:00Z"}
    assert shopify_delivery(world, "fulfillments/update", one, "w-drop-2").status_code == 200
    dropped = shipments(world)["#5301 box 2"]
    assert dropped["status"] == "stopped" and "taken off the order" in dropped["note"]
    assert shipments(world)["#5301"]["status"] != "stopped"
    world.track17.set_status(second, "Delivered", "Delivered_Other")
    world.track17.push(second)
    assert shipments(world)["#5301 box 2"]["status"] == "stopped"

    again = {**body, "updated_at": "2026-12-20T12:00:00Z"}
    assert shopify_delivery(world, "fulfillments/update", again, "w-drop-3").status_code == 200
    world.until(lambda: shipments(world)["#5301 box 2"]["status"] != "stopped")


def test_a_carrier_code_the_column_cannot_hold_is_refused_in_words_and_nothing_is_saved(world):
    body = {"order_id": "5009", "tracking_number": "RR000000005CN", "carrier": 2147483648}
    refused = world.call("POST", "/api/shipments", key="operator", json=body)
    assert refused.status_code == 422, refused.text
    assert "5009" not in shipments(world)


def test_a_status_17track_stopped_pushing_is_asked_about_and_an_older_push_or_message_changes_nothing(world, connected, monkeypatch):
    first, right = "RR111111111CN", "RR222222222CN"
    wrong = {"order_id": 5101, "status": "success", "tracking_number": first, "email": "late@example.test", "created_at": "2026-12-20T10:00:00+08:00",
             "updated_at": "2026-12-20T10:00:00+08:00"}
    held = lambda: shipments(world)["5101"]
    shopify_delivery(world, "fulfillments/update", {**wrong, "tracking_number": right, "updated_at": "2026-12-20T11:00:00+08:00"}, "w-late-new")
    world.until(lambda: shipments(world).get("5101", {}).get("task_id"))
    # the message with the mistyped number arrives after the correction, as a retry does
    assert shopify_delivery(world, "fulfillments/create", wrong, "w-late-old").status_code == 200
    time.sleep(2)
    assert held()["tracking_number"] == right and held()["told_number"] == right

    # a failure that cannot be handled is said on the row; 17TRACK then delivers and its pushes are all lost
    monkeypatch.setattr(world.clickup, "_comment", lambda tid, body: world.clickup._error(500, "down", "ECODE_1"))
    world.track17.set_status(right, "DeliveryFailure", "DeliveryFailure_Other")
    assert world.track17.push(right) == 500
    assert held()["note"].startswith("A tracking status could not be handled yet") and held()["status"] == "tracking"
    monkeypatch.undo()
    # a second missed delivery reads the same as the first: its later carrier time is what says it is news, though both of its pushes were lost
    assert world.track17.push(right) == 200
    failures = lambda: [c["text"] for c in world.clickup.comments[held()["task_id"]]].count("DeliveryFailure: DeliveryFailure_Other")
    assert failures() == 1
    world.track17.set_status(right, "InTransit", "InTransit_PickedUp")
    world.track17.set_status(right, "DeliveryFailure", "DeliveryFailure_Other")
    world.rows("update shipment set updated_at = now() - interval '7 hours', asked_at = null where order_id = '5101' returning 1")
    world.tick()
    world.until(lambda: failures() == 2)

    world.track17.set_status(right, "Delivered", "Delivered_Other")
    world.tick()
    assert held()["status"] == "problem", "news a moment old is not asked about"
    world.rows("update shipment set updated_at = now() - interval '7 hours', asked_at = null where order_id = '5101' returning 1")
    world.tick()
    world.until(lambda: held()["status"] == "delivered")
    assert held()["note"] is None or not held()["note"].startswith("A tracking status")
    assert world.rows("select asked_at is not null from shipment where order_id = '5101'") == [(True,)]

    world.track17.set_status(right, "DeliveryFailure", "DeliveryFailure_Other")
    assert world.track17.push(right) == 200
    assert (held()["status"], held()["tracking_status"]) == ("delivered", "Delivered")
    # the ticks above took the other tools' turns, which the tests after this one count
    world.rows("update tool_connection set next_run_at = now() returning 1")


def test_a_receipt_uploaded_or_dropped_in_the_folder_is_read_checked_and_filed(world, connected):
    good = [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "80.00"), ("DISCOUNT", "5.00"), ("TAX", "6.00"), ("TOTAL", "81.00"))]
    world.textract.load(PNG, good)
    upload = {"name": "taxi.png", "content_base64": base64.b64encode(PNG).decode()}
    first = world.call("POST", "/api/receipts", key="operator", json=upload)
    assert first.status_code == 200, first.text
    row = first.json()
    assert row["status"] == "ok" and row["filed_path"].startswith("/receipts/filed/") and row["filed_link"]
    assert world.call("POST", "/api/receipts", key="operator", json=upload).json()["already_read"]
    said("uploaded", row)
    # a correction typed on a screen that still shows another total is refused, and nothing changes
    old = world.call("POST", "/api/receipts/%s/edit" % row["id"], key="operator", json={"figures": {"TAX": "7.00"}, "seen": {"TOTAL": "99.00"}})
    assert old.status_code == 409 and "changed since you saw them" in old.json()["detail"], old.text
    seen = {**{kind: figure["amount"] for kind, figure in row["fields"].items()}, "vendor": row["vendor"] or ""}
    same = world.call("POST", "/api/receipts/%s/edit" % row["id"], key="operator", json={"figures": {"TAX": "6.00"}, "seen": seen})
    assert same.status_code == 200 and same.json()["fields"]["TAX"]["amount"] == row["fields"]["TAX"]["amount"], same.text

    off = b"\x89PNG-does-not-add-up"
    world.textract.load(off, [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "80.00"), ("TAX", "6.00"), ("TOTAL", "90.00"))])
    world.dropbox.put("/receipts/inbox/lunch.png", off)
    body = world.dropbox.webhook_body("dbid:stand-in")
    headers = {"X-Dropbox-Signature": world.dropbox.webhook_signature(body), "Content-Type": "application/json"}
    assert httpx.post(world.base + connected["dropbox"], content=body, headers=headers, timeout=30).status_code == 200
    lunch = world.until(lambda: [r for r in world.call("GET", "/api/receipts").json()["receipts"] if r["name"] == "lunch.png" and r["filed_path"]])[0]
    assert lunch["source"] == "dropbox" and lunch["status"] == "needs_review" and lunch["problems"]
    said("from the folder", lunch)
    assert httpx.post(world.base + connected["dropbox"], content=body, headers={"X-Dropbox-Signature": "0" * 64}, timeout=30).status_code == 403
    assert world.call("POST", "/api/receipts/%s/confirm" % lunch["id"], key="other").status_code == 404
    assert world.call("POST", "/api/receipts/%s/confirm" % lunch["id"], key="operator").status_code == 200
    assert world.call("POST", "/api/receipts/%s/remove" % lunch["id"], key="operator").status_code == 200
    gone = world.call("POST", "/api/receipts/%s/confirm" % lunch["id"], key="operator")
    assert gone.status_code == 404 and gone.json()["detail"] == "That receipt was already removed.", gone.text
    assert world.call("GET", "/api/receipts", key="other").json()["receipts"] == []


def test_an_ad_plan_only_reads_and_the_account_changes_on_a_confirmed_press(world, connected):
    created = {"name": "Winter", "objective": "OUTCOME_SALES", "spend_cap": 500000}
    assert world.call("POST", "/api/ads/campaigns", json=created).json()["dry_run"] is True and world.ads.campaigns == {}
    assert world.call("POST", "/api/ads/campaigns", key="operator", json={**created, "confirm": True}).status_code == 403
    campaign = world.call("POST", "/api/ads/campaigns", json={**created, "confirm": True}).json()["campaign_id"]
    adset = world.ads.add_adset(campaign, daily_budget=1000)
    winner, loser = world.ads.add_ad(adset), world.ads.add_ad(adset)
    for back in range(1, 15):
        day = (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat()
        world.ads.add_insight(winner, day, "10.00", purchases="2", value="60.00")
        world.ads.add_insight(loser, day, "10.00", purchases="0", value="0")
    policy = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}
    plan = world.call("POST", "/api/ads/plans", key="operator", json={"policy": policy, "daily": True})
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    assert world.ads.ads[loser]["status"] == "ACTIVE", "a plan only reads"
    kinds = {a["kind"]: a["object_id"] for a in plan["actions"]}
    assert kinds.get("PAUSE_AD") == loser, plan
    said("plan", plan["actions"])
    # a screen still showing other limits, or the daily tick off, may not put them back
    older = {"policy": {**policy, "budget_ceiling": 50000}, "daily": True, "was": {**policy, "budget_ceiling": 50000, "daily": True}}
    for stale in (older, {"policy": policy, "daily": False, "was": {**policy, "daily": False}}):
        refused = world.call("POST", "/api/ads/plans", key="operator", json=stale)
        assert refused.status_code == 409 and "limits were changed since you saw them" in refused.text, refused.text

    assert world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={}).json()["dry_run"] is True and world.ads.ads[loser]["status"] == "ACTIVE"
    assert world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], key="operator", json={"confirm": True}).status_code == 403
    applied = world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={"confirm": True})
    assert applied.status_code == 200, applied.text
    assert world.ads.ads[loser]["status"] == "PAUSED"
    again = world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={"confirm": True}).json()
    assert not [w for w in again["writes"] if w["outcome"] == "APPLIED" and w["at"] > applied.json()["writes"][-1]["at"]], "nothing is written twice"
    said("applied", applied.json()["writes"])

    # switched back on by hand, the same ad is paused again by a new plan: what an earlier plan wrote does not stand for this one
    world.ads.ads[loser]["status"] = "ACTIVE"
    second = world.call("POST", "/api/ads/plans", key="operator", json={"policy": policy, "daily": True}).json()
    # a page still showing the first plan is told it changed, so it reads the newer one
    old = world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={"confirm": True})
    assert old.status_code == 409 and "out of date" in old.json()["detail"], old.text
    assert world.call("POST", "/api/ads/plans/%s/apply" % second["id"], json={"confirm": True}).status_code == 200
    assert world.ads.ads[loser]["status"] == "PAUSED"

    paused = world.call("POST", "/api/ads/objects/%s/status" % campaign, json={"status": "PAUSED", "confirm": True})
    capped = world.call("POST", "/api/ads/campaigns/%s/spend-cap" % campaign, json={"amount": 600000, "confirm": True})
    assert paused.status_code == capped.status_code == 200, (paused.text, capped.text)
    assert world.ads.campaigns[campaign]["status"] == "PAUSED" and world.ads.campaigns[campaign]["spend_cap"] == 600000
    # a removed cap reads back as the number that removes it, which is no amount of money
    assert world.call("POST", "/api/ads/campaigns/%s/spend-cap" % campaign, json={"remove": True, "confirm": True}).status_code == 200
    third = world.call("POST", "/api/ads/plans", key="operator", json={"policy": policy, "daily": True}).json()
    assert {c["id"]: c["spend_cap"] for c in third["campaigns"]}[campaign] is None, third["campaigns"]
    state = world.call("GET", "/api/ads", key="viewer").json()
    assert state["daily"] is True and len(state["writes"]) >= 4
    assert world.call("GET", "/api/ads", key="other").json() == {"plan": None, "writes": [], "daily": False}

    before = world.rows("select count(*) from ad_plan")[0][0]
    world.tick()
    world.until(lambda: world.rows("select count(*) from ad_plan where trigger = 'clock'")[0][0] == 1)
    assert world.rows("select count(*) from ad_plan")[0][0] == before + 1
    said("the clock's plan", world.call("GET", "/api/ads").json()["plan"]["trigger"])


def test_comments_wait_for_a_person_until_automatic_answering_is_confirmed(world, connected):
    post = world.page.add_post("New mugs")
    price = world.page.add_comment(post, "how much is it?")
    spam = world.page.add_comment(post, "cheap followers http://spam.example", from_id="9002")
    broken = world.page.add_comment(post, "my mug arrived in pieces", from_id="9004")
    rules = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "Prices are on the product page."}], "hide_links": True}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": True}).status_code == 422
    assert world.call("POST", "/api/comments/rules", json={"rules": rules}).status_code == 200
    # a save made from an older screen does not put back what was changed
    late = world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False, "seen": {"rules": {}, "auto": False}})
    assert late.status_code == 409 and "changed since you saw them" in late.json()["detail"]
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False, "seen": {"rules": rules, "auto": False}}).status_code == 200
    swept = world.call("POST", "/api/comments/sweep", key="operator")
    assert swept.status_code == 200, swept.text
    queue = {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}
    assert queue[price]["suggested"] == "reply" and queue[spam]["suggested"] == "hide"
    assert queue[broken]["reason"] == "no rule covers it", "a complaint no keyword covers waits for a person"
    assert not world.page.replies_by_page(price) and not world.page.comments[spam]["is_hidden"], "nothing was written to the Page"
    said("swept", swept.json())

    ask = {"action": "reply", "text": "Prices are on the product page."}
    assert world.call("POST", "/api/comments/%s/resolve" % price, key="operator", json=ask).json()["dry_run"] is True and not world.page.replies_by_page(price)
    done = world.call("POST", "/api/comments/%s/resolve" % price, key="operator", json={**ask, "confirm": True})
    assert done.status_code == 200 and len(world.page.replies_by_page(price)) == 1, done.text
    assert world.call("POST", "/api/comments/%s/resolve" % price, key="operator", json={**ask, "confirm": True}).status_code == 409
    assert world.call("POST", "/api/comments/%s/resolve" % spam, key="operator", json={"action": "hide", "confirm": True}).status_code == 200
    assert world.page.comments[spam]["is_hidden"]
    said("answered", done.json())

    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": True, "confirm": True}).status_code == 200
    late = world.page.add_comment(post, "and how much to ship?", from_id="9003")
    body = world.page.webhook_body(late)
    signature = "sha256=" + hmac.new(meta_page_fake.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    pushed = httpx.post(world.base + connected["meta_page"], content=body, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"}, timeout=30)
    assert pushed.status_code == 200 and len(world.page.replies_by_page(late)) == 1, pushed.text
    said("pushed with automatic answering on", pushed.json())
    hello = httpx.get(world.base + connected["meta_page"], params={"hub.mode": "subscribe", "hub.verify_token": meta_page_fake.VERIFY_TOKEN, "hub.challenge": "42"}, timeout=30)
    assert hello.text == "42"
    assert world.call("GET", "/api/comments", key="other").json()["queue"] == []


def test_a_follow_up_the_page_has_written_after_is_marked_and_never_answered_by_itself(world, connected):
    since = "the Page has written in this thread since, so check before you answer"
    rules = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "Prices are on the product page."}]}

    def follow_up(parent, message, at, from_id="9020"):
        made = world.page.add_comment(parent, message, from_id=from_id)
        world.page.comments[made]["created_time"] = "2026-12-02T%s:00+0000" % at
        return made

    def read():
        assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
        return {c["comment_id"]: c for c in world.call("GET", "/api/comments?all=true").json()["queue"]}

    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False}).status_code == 200
    first = world.page.add_comment(world.page.add_post("Mugs abroad"), "do you post abroad", from_id="9020")
    follow = follow_up(first, "and how much to Norway?", "01:00")
    waiting = read()[follow]
    assert waiting["reason"] != since and waiting["suggested"] == "review", waiting
    follow_up(first, "Yes, Norway too, $12.", "02:00", from_id=world.page.page_id)
    held = read()[follow]
    assert held["reason"] == since and held["suggested"] is None and held["suggested_reply"] is None, held
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": True, "confirm": True}).status_code == 200
    assert {c["comment_id"]: c for c in world.call("GET", "/api/comments?all=true").json()["queue"]}[follow]["reason"] == since, "saving the rules offers nothing to send"
    earlier = follow_up(first, "how much is the big one?", "01:30", from_id="9021")
    later = follow_up(first, "how much is the small one?", "03:00", from_id="9022")
    queue = read()
    assert queue[earlier]["reason"] == since and queue[later]["reason"] != since, "only what was written before the Page's answer is marked"
    assert queue[follow]["reason"] == since and not world.page.replies_by_page(follow) and not world.page.replies_by_page(earlier)
    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200


def test_waiting_comments_are_judged_again_and_say_who_wrote_them_on_what(world, connected):
    post = world.page.add_post("Autumn blend is back")
    ship = world.page.add_comment(post, "do you ship to Cebu", from_id="9010")
    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    held = {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}[ship]
    assert held["reason"] == "no rule covers it" and held["suggested"] is None
    assert held["author"] == "Someone" and held["post_message"] == "Autumn blend is back" and held["permalink"].endswith(ship) and held["written_at"]

    rules = {"reply_rules": [{"name": "shipping", "keywords": ["ship"], "reply": "We ship nationwide."}]}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False}).status_code == 200
    held = {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}[ship]
    assert held["suggested"] == "reply" and held["suggested_reply"] == "We ship nationwide." and held["reason"] == "intent shipping", "saving the rules sorts what waits"
    assert not world.page.replies_by_page(ship), "saving writes nothing to the Page"

    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    held = {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}[ship]
    assert held["reason"] == "no rule covers it" and held["suggested_reply"] is None, "a rule taken away is no longer suggested"


def test_the_newest_waiting_comments_are_listed_with_how_many_wait_and_a_refused_reply_follows_the_rules(world, connected):
    world.rows("insert into page_comment (tenant_id, comment_id, message, reason, created_at) select %s, 'old-' || n, 'older', 'no rule covers it', now() - interval '1 day' from generate_series(1, 120) n", world.tenant)
    world.rows("insert into page_comment (tenant_id, comment_id, message, reason, suggested, suggested_reply) values (%s, 'late', 'where is my parcel', 'The automatic reply was not posted: no permission', 'reply', 'We are open.')", world.tenant)
    try:
        listed = world.call("GET", "/api/comments").json()
        assert listed["waiting"] > 120 and len(listed["queue"]) == 100 and listed["queue"][0]["comment_id"] == "late", "the newest is never left out"
        assert len(world.call("GET", "/api/comments?all=true").json()["queue"]) == listed["waiting"]
        rules = {"reply_rules": [{"name": "parcel", "keywords": ["parcel"], "reply": "We are closed today."}]}
        assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False}).status_code == 200
        held = world.call("GET", "/api/comments").json()["queue"][0]
        assert held["suggested_reply"] == "We are closed today.", "the reply offered is the one the rules give now"
        assert held["reason"].startswith("The automatic reply was not posted"), "and why it waits stays said"
    finally:
        world.rows("delete from page_comment where comment_id = 'late' or comment_id like 'old-%%'")
        world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False})


def test_a_comment_gone_from_the_page_leaves_the_list_and_one_left_or_shown_can_come_back(world, connected):
    def waiting():
        return {c["comment_id"]: c for c in world.call("GET", "/api/comments?all=true").json()["queue"]}

    def sweep():
        swept = world.call("POST", "/api/comments/sweep", key="operator")
        assert swept.status_code == 200, swept.text
        return swept.json()["outcomes"]

    def answer(comment_id, **body):
        return world.call("POST", "/api/comments/%s/resolve" % comment_id, key="operator", json={**body, "confirm": True}).json()

    def reopen(comment_id, key="operator"):
        return world.call("POST", "/api/comments/%s/reopen" % comment_id, key=key)

    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200
    post = world.page.add_post("Winter menu")
    asked = world.page.add_comment(post, "is there parking?", from_id="9020")
    under = world.page.add_comment(asked, "yes there is", from_id="9021")
    removed = world.page.add_comment(post, "where are you?", from_id="9022")
    pressed = world.page.add_comment(post, "are you open?", from_id="9023")
    sweep()
    assert {asked, under, removed, pressed} <= set(waiting())

    assert answer(asked, action="delete")["done"] is True
    assert under not in waiting(), "the reply under a deleted comment goes with it"

    del world.page.comments[removed]
    assert sweep()["GONE"] == 1 and removed not in waiting(), "removed on the Page, so it stops waiting"

    del world.page.comments[pressed]
    gone = answer(pressed, action="reply", text="Yes, until nine.")
    assert gone["done"] is True and "no longer on the Page" in gone["message"] and pressed not in waiting()

    left = world.page.add_comment(post, "how much is the soup?", from_id="9024")
    sweep()
    assert reopen(left).status_code == 404, "it has not been left"
    assert answer(left, action="leave")["done"] is True and left not in waiting()
    listed = [d for d in world.call("GET", "/api/comments").json()["done"] if d["comment_id"] == left]
    assert [(d["action"], d["message"]) for d in listed] == [("LEAVE", "how much is the soup?")]
    assert reopen(left, key="other").status_code == 404
    assert reopen(left).status_code == 200 and waiting()[left]["reason"] == "you put it back"
    rules = {"reply_rules": [{"name": "soup", "keywords": ["soup"], "reply": "It is on the menu."}]}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": True, "confirm": True}).status_code == 200
    try:
        sweep()
        assert not world.page.replies_by_page(left) and left in waiting(), "one a person put back waits for the person"
    finally:
        world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False})

    spam = world.page.add_comment(post, "free phones http://spam.example", from_id="9025")
    sweep()
    assert answer(spam, action="hide")["done"] is True and world.page.comments[spam]["is_hidden"]
    assert world.call("POST", "/api/comments/%s/unhide" % spam, key="operator", json={"confirm": True}).status_code == 200
    assert reopen(spam).status_code == 200 and waiting()[spam]["reason"] == "hidden, then shown again"
    assert answer(spam, action="hide")["done"] is True and world.page.comments[spam]["is_hidden"], "a shown comment can be hidden again"
    assert not [d for d in world.call("GET", "/api/comments").json()["done"] if d["action"] == "BACK"], "the mark is not something done on the Page"


def test_a_disconnected_page_takes_its_waiting_comments_with_it_and_a_store_its_open_disputes(world, connected):
    def waiting():
        return {c["comment_id"] for c in world.call("GET", "/api/comments").json()["queue"]}

    def connect(**changed):
        answer = world.call("POST", "/api/tools/meta_page", json={"fields": {**TOOL_FIELDS["meta_page"], **changed}})
        assert answer.status_code == 201, answer.text

    world.rows("insert into page_comment (tenant_id, comment_id, message, reason) values (%s, 'mine', 'do you deliver', 'no rule covers it')", world.tenant)
    account = world.rows("select account from tool_connection where tool = 'meta_page' and tenant_id = %s", world.tenant)[0][0]
    assert world.call("POST", "/api/tools/meta_page/disconnect").status_code == 200
    connect()
    assert "mine" in waiting(), "the same Page connected again keeps what waited"
    assert world.call("POST", "/api/tools/meta_page/disconnect").status_code == 200
    world.rows("update page_comment set closed_by = replace(closed_by, %s, 'another-page') where comment_id = 'mine'", account)
    connect()
    assert "mine" not in waiting(), "another Page does not get them"

    world.rows("update platform_connection set status = 'revoked' where id = %s", world.store)
    try:
        assert world.call("GET", "/api/disputes").json()["queue"] == [], "a disconnected store asks for no evidence"
    finally:
        world.rows("update platform_connection set status = 'active' where id = %s", world.store)


def test_a_key_without_downloads_takes_no_receipts_file(world, connected):
    made = world.call("POST", "/api/access/keys", json={"label": "wall screen", "role": "viewer", "downloads": False})
    assert made.status_code == 201, made.text
    world.keys["screen"] = made.json()["key"]
    refused = world.call("GET", "/api/receipts/export", key="screen")
    assert refused.status_code == 403 and "Downloads are off" in refused.text
    assert world.call("GET", "/api/receipts", key="screen").status_code == 200, "it still reads them on the page"


def test_every_receipt_is_exported_and_a_repeat_or_a_folder_in_the_folder_read_is_said(world, connected):
    fields = [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "20.00"), ("TAX", "2.00"), ("TOTAL", "22.00"))]
    first = b"\x89PNG-repeat-me"
    world.textract.load(first, fields)
    assert world.call("POST", "/api/receipts/inbox", key="operator").status_code == 200
    world.dropbox.put("/receipts/inbox/a.png", first)
    assert world.call("POST", "/api/receipts/inbox", key="operator").json()["read"] == 1
    world.dropbox.put("/receipts/inbox/copy-of-a.png", first)
    world.dropbox.put("/receipts/inbox/march/b.png", first)
    answer = world.call("POST", "/api/receipts/inbox", key="operator").json()
    assert (answer["read"], answer["already_read"], answer["skipped"]) == (0, 1, 1), answer
    assert answer["skipped_files"][0]["name"] == "march" and "Folders inside" in answer["skipped_files"][0]["reason"]
    exported = world.call("GET", "/api/receipts/export").json()["receipts"]
    assert "a.png" in {r["name"] for r in exported}
    assert world.call("GET", "/api/receipts/export", key="other").json()["receipts"] == []
    held = len(exported)
    world.rows("insert into receipt (tenant_id, sha256, name, source, status) select tenant_id, 'bulk-' || n, 'bulk-' || n || '.png', 'upload', 'needs_review' "
               "from receipt, generate_series(1, 10001) n where name = 'a.png'")
    try:
        assert len(world.call("GET", "/api/receipts/export").json()["receipts"]) == held + 10001, "the books get every receipt, however many there are"
    finally:
        world.rows("delete from receipt where sha256 like 'bulk-%%'")


def test_a_store_s_disputes_are_queued_by_what_is_due_with_what_the_packet_lacks(world, connected):
    customer = world.shopify.add_customer()
    order = world.shopify.add_order(customer, total="80.00")
    due = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    world.shopify.add_dispute(order, amount="80.00", reason="PRODUCT_NOT_RECEIVED", evidence_due_by=due)
    assert world.call("POST", "/api/disputes/refresh", key="other", json={"connection_id": world.store}).status_code == 404
    read = world.call("POST", "/api/disputes/refresh", key="operator", json={"connection_id": world.store})
    assert read.status_code == 200 and read.json()["problem"] is None and read.json()["read"] == 1, read.text
    desk = world.call("GET", "/api/disputes", key="viewer").json()
    (item,) = desk["queue"]
    assert item["missing"] and item["hours_left"] is not None
    said("desk", item)
    facts = {"connection_id": world.store, "dispute_id": item["dispute_id"], "facts": {"ordered_at": "2026-12-01", "customer_messages": 2}}
    assert world.call("POST", "/api/disputes/facts", key="operator", json=facts).status_code == 200
    after = world.call("GET", "/api/disputes").json()["queue"][0]
    # a date and a count are notes about the documents, which are still to be attached
    assert after["missing"] == item["missing"] and after["noted"] == ["order_confirmation", "customer_messages"], after
    said("after the typed facts", after["noted"])
    for wrong, why in (({"customer_ip": "999.1.1.1"}, "IP address"), ({"delivered_at": "2026-11-01"}, "before the order date"),
                       ({"refunded_total": 999999900}, "more than the whole order")):
        refused = world.call("POST", "/api/disputes/facts", key="operator", json={**facts, "facts": wrong})
        assert refused.status_code != 200 and why in refused.text, (wrong, refused.text)
    fine = {**facts, "facts": {"customer_ip": "2001:db8::7", "delivered_at": "2026-12-03", "refunded_total": 100}}
    assert world.call("POST", "/api/disputes/facts", key="operator", json=fine).status_code == 200
    assert world.call("GET", "/api/disputes", key="other").json()["queue"] == []
    # a screen opened before a colleague saved says what its box showed, and is refused rather than writing over them
    stale = {**facts, "facts": {"customer_ip": "192.0.2.9", "cvv_result": "M"}, "was": {"customer_ip": "", "cvv_result": ""}}
    refused = world.call("POST", "/api/disputes/facts", key="operator", json=stale)
    assert refused.status_code == 409 and "Customer IP address was changed since you saw it" in refused.text, refused.text
    assert world.call("GET", "/api/disputes").json()["queue"][0]["typed"]["customer_ip"] == "2001:db8::7"
    seen = {**stale, "was": {"customer_ip": "2001:db8::7", "cvv_result": ""}}
    assert world.call("POST", "/api/disputes/facts", key="operator", json=seen).status_code == 200
    assert world.call("POST", "/api/disputes/facts", key="operator", json={**stale, "was": {}}).status_code == 200, "what is already held is no change"

    world.shopify.add_dispute(order, amount="20.00", type="INQUIRY", evidence_due_by=due)
    world.rows("update shopify_dispute_read set tried_at = now() - interval '7 hours'")
    world.tick()
    world.until(lambda: len(world.call("GET", "/api/disputes").json()["queue"]) == 2)
    said("after the clock", [q["amount"] for q in world.call("GET", "/api/disputes").json()["queue"]])


def test_field_service_jobs_are_connected_as_platforms_and_synced_into_the_figures(world):
    today = datetime.now(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    world.sm8.add("job", date=yesterday, status="Completed", completion_date=yesterday + " 16:00:00", active=1)
    world.sm8.add("job", date=yesterday, status="Work Order", completion_date="0000-00-00 00:00:00", active=1)
    world.st.set_rows("jpm", "jobs", [{"id": 1, "createdOn": yesterday + "T09:00:00Z", "completedOn": yesterday + "T15:00:00Z"}])
    for platform, credentials, keys in (
        ("servicem8", {"api_key": servicem8_fake.API_KEY}, ("sm8_jobs_created", "sm8_jobs_completed")),
        ("servicetitan", {"tenant_id": "1234567", "client_id": "cid.test", "client_secret": "secret-test", "app_key": "ak1.test"}, ("st_jobs_created", "st_jobs_completed")),
    ):
        made = world.call("POST", "/api/platforms/%s/connections" % platform, json={"credentials": credentials})
        assert made.status_code == 201, made.text
        connection = made.json()["id"]
        assert world.call("POST", "/api/sync", json={"connection_id": connection, "days": 3}).status_code == 202

        def figures():
            points = world.call("GET", "/api/kpis", params={"days": 7, "connection_id": connection}).json()["points"]
            return {(p["metric_key"], p["observed_on"]): p["value_numeric"] for p in points}

        got = world.until(figures)
        assert got[(keys[0], yesterday)] == (2 if platform == "servicem8" else 1) and got[(keys[1], yesterday)] == 1, got
        said(platform, {k[0]: v for k, v in got.items() if k[1] == yesterday})


def test_closing_a_jira_issue_closes_the_ledger_ticket_through_the_receiver_script(tmp_path):
    with FakeJira() as jira:
        env = {**os.environ, "JIRA_EMAIL": JIRA_EMAIL, "JIRA_API_TOKEN": JIRA_TOKEN, "JIRA_WEBHOOK_SECRET": "stand-in-jira-secret", "PYTHONDONTWRITEBYTECODE": "1"}
        log = tmp_path / "build.log"
        log.write_text("step test\nAssertionError: the total is wrong\n", encoding="utf-8")
        ledger = str(tmp_path / "ledger")
        made = subprocess.run([sys.executable, "scripts/failure_to_ticket.py", "--sink", "jira", "--jira-url", jira.url, "--jira-project", "OPS", "--log", str(log), "--pipeline", "web-ci",
                               "--stage", "tests", "--run-id", "41", "--run-url", "https://ci.example.test/41", "--ledger-dir", ledger], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=60)
        assert made.returncode == 0, made.stderr
        port = free_port()
        server = subprocess.Popen([sys.executable, "scripts/jira_webhook_server.py", "--jira-url", jira.url, "--ledger-dir", ledger, "--port", str(port), "--for", "8"],
                                  cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        try:
            first = server.stdout.readline()
            hook = first.split("/hooks/jira/")[1].split()[0]
            (issue_id,) = list(jira.issues)
            jira.set_status(issue_id, "Done")
            event = {"webhookEvent": "jira:issue_updated", "issue": {"id": issue_id, "fields": {}}}
            url = "http://127.0.0.1:%d/hooks/jira/%s" % (port, hook)
            assert FakeJira.deliver(url, event, "stand-in-jira-secret") == 200
            assert FakeJira.deliver(url, event, "wrong-secret") == 401
            rest = server.communicate(timeout=30)[0]
        finally:
            server.kill()
        assert server.returncode == 0, rest
        import sqlite3

        with sqlite3.connect(str(tmp_path / "ledger" / "jira.db")) as db:
            states = [r[0] for r in db.execute("select state from tickets")]
        assert states == ["closed"], states
        said("ticket", {"made": made.stdout.strip(), "after": states, "server": rest.strip()})


def test_another_folder_or_ad_account_starts_clean(world, connected):
    def save(tool, **changed):
        answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": {**TOOL_FIELDS[tool], **changed}})
        assert answer.status_code == 201, answer.text

    def kept(tool):
        return world.rows("select settings from tool_connection where tool = %s and tenant_id = %s", tool, world.tenant)[0][0]

    world.rows("update tool_connection set settings = %s::jsonb where tool in ('dropbox', 'meta_ads') and tenant_id = %s", json.dumps({"cursor": "held", "currency": "USD"}), world.tenant)
    save("dropbox")
    save("meta_ads")
    assert kept("dropbox")["cursor"] == "held" and kept("meta_ads")["currency"] == "USD", "the same folder and account keep what they had"
    world.rows("insert into ad_plan (tenant_id, since, day, policy, trigger, account) values (%s, current_date, current_date, '{}', 'person', 'act_1234567')", world.tenant)
    save("dropbox", inbox_folder="/scans")
    save("meta_ads", ad_account_id="act_7654321")
    assert kept("dropbox") == {} and kept("meta_ads") == {}
    assert world.call("GET", "/api/ads").json()["plan"] is None, "the other account's plan is not shown"
    world.rows("update tool_connection set settings = %s::jsonb where tool = 'meta_page' and tenant_id = %s", json.dumps({"auto": True, "rules": {"hide": ["spam"]}}), world.tenant)
    world.rows("insert into page_comment (tenant_id, comment_id, message, reason) values (%s, 'c-old', 'old page', 'question')", world.tenant)
    world.rows("update tool_connection set account = 'another-page' where tool = 'meta_page' and tenant_id = %s", world.tenant)
    save("meta_page")
    assert kept("meta_page") == {}, "another Page starts with no rules and no automatic replies"
    assert world.rows("select status from page_comment where comment_id = 'c-old' and tenant_id = %s", world.tenant) == [("closed",)]


def test_a_comment_dealt_with_on_facebook_leaves_the_list_and_another_pages_are_not_offered_back(world, connected):
    def waiting():
        return {c["comment_id"] for c in world.call("GET", "/api/comments?all=true").json()["queue"]}

    def done():
        return {d["comment_id"] for d in world.call("GET", "/api/comments").json()["done"]}

    def sweep():
        swept = world.call("POST", "/api/comments/sweep", key="operator")
        assert swept.status_code == 200, swept.text
        return swept.json()["outcomes"]

    def answer(comment_id, **body):
        return world.call("POST", "/api/comments/%s/resolve" % comment_id, key="operator", json={**body, "confirm": True}).json()

    def connected_as(account):
        world.rows("update tool_connection set account = %s where tool = 'meta_page' and tenant_id = %s", account, world.tenant)

    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200
    post = world.page.add_post("Spring menu")
    answered = world.page.add_comment(post, "do you have parking?", from_id="9030")
    concealed = world.page.add_comment(post, "is it free?", from_id="9031")
    pressed = world.page.add_comment(post, "what time do you open?", from_id="9032")
    left = world.page.add_comment(post, "is it new?", from_id="9034")
    sweep()
    assert {answered, concealed, pressed, left} <= waiting()

    world.page.add_comment(answered, "Yes, we do.", from_id=meta_page_fake.PAGE_ID)
    world.page.comments[concealed]["is_hidden"] = True
    assert sweep()["ANSWERED"] == 2 and not {answered, concealed} & waiting(), "dealt with on Facebook, so it stops waiting"

    early = world.page.add_comment(post, "any vegan options?", from_id="9033")
    world.page.add_comment(early, "Yes.", from_id=meta_page_fake.PAGE_ID)
    counts = sweep()
    assert early not in waiting() and not counts.get("QUEUED") and not counts.get("ANSWERED"), "answered before it was ever read, so it never waits"

    world.page.add_comment(pressed, "From nine.", from_id=meta_page_fake.PAGE_ID)
    out = answer(pressed, action="reply", text="We open at nine.")
    assert out["done"] is True and "already there" in out["message"] and pressed not in waiting()
    assert len(world.page.replies_by_page(pressed)) == 1

    assert answer(left, action="leave")["done"] is True and left in done()
    account = "page %s" % meta_page_fake.PAGE_ID
    connected_as("page 999000999")  # another Page in this one's place
    try:
        assert left not in done(), "what was left on another Page is not offered back"
    finally:
        connected_as(account)
    assert left in done()


def test_the_newest_written_are_listed_first_and_one_put_back_can_be_seen(world, connected):
    def first():
        return world.call("GET", "/api/comments").json()["queue"][0]["comment_id"]

    add = "insert into page_comment (tenant_id, comment_id, message, reason, written_at, created_at) values (%s, %s, 'w', 'no rule covers it', %s, now() - interval '%s days')"
    world.rows("insert into page_comment (tenant_id, comment_id, message, reason, written_at) select %s, 'bulk-' || n, 'older', 'no rule covers it', '2027-01-01T00:00:00+0000' from generate_series(1, 110) n", world.tenant)
    try:
        # read first and so stored first, but written last: by a date from a read, then by seconds from a delivery
        world.rows(add % ("%s", "%s", "%s", 3), world.tenant, "w-read", "2027-01-05T00:00:00+0000")
        assert first() == "w-read"
        world.rows(add % ("%s", "%s", "%s", 3), world.tenant, "w-sent", "1800000000")
        assert first() == "w-sent"
        world.rows(add % ("%s", "%s", "%s", 3), world.tenant, "w-back", "2026-01-01T00:00:00+0000")
        assert world.call("POST", "/api/comments/w-back/resolve", key="operator", json={"action": "leave", "confirm": True}).json()["done"] is True
        assert world.call("POST", "/api/comments/w-back/reopen", key="operator").status_code == 200
        assert first() == "w-back", "one a person put back is listed, however old it is"
    finally:
        world.rows("delete from page_comment where comment_id like 'bulk-%%' or comment_id like 'w-%%'")
        world.rows("delete from page_comment_action where key like '%%:w-back'")


def test_a_refused_post_or_a_rate_limit_leaves_the_rest_of_the_sweep_handled(world, connected):
    assert world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False}).status_code == 200
    posts = [world.page.add_post("Refusal %d" % n) for n in range(3)]
    complaints = [world.page.add_comment(post, "mine arrived broken", from_id="9040") for post in posts]

    def waiting():
        return {c["comment_id"] for c in world.call("GET", "/api/comments?all=true").json()["queue"]}

    for refusal, held in ((world.page.deny_read, {complaints[0], complaints[2]}), (world.page.throttle_read, {complaints[0]})):
        world.rows("delete from page_comment where comment_id = any(%s)", complaints)
        refusal.add(posts[1])
        try:
            swept = world.call("POST", "/api/comments/sweep", key="operator")
            assert swept.status_code != 200, "the refusal is still said"
            # a post that cannot be read is passed over; a rate limit ends the reading there
            assert held <= waiting() and complaints[1] not in waiting()
        finally:
            refusal.clear()
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert set(complaints) <= waiting()


def test_a_new_comment_of_the_page_on_its_own_post_leaves_what_waits_there_alone(world, connected):
    # an earlier test disconnects the Page, so the address its deliveries go to is asked for again
    hook = world.call("POST", "/api/tools/meta_page", json={"fields": TOOL_FIELDS["meta_page"]}).json()["hook_path"]
    rules = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "It is 499 pesos."}]}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": False}).status_code == 200
    post = world.page.add_post("Free shipping")
    asked = world.page.add_comment(post, "how much is it?", from_id="9041")
    note = world.page.add_comment(post, "Free shipping this weekend, everyone!", from_id=meta_page_fake.PAGE_ID)
    world.page.comments[note]["created_time"] = "2026-12-03T00:00:00+0000"

    def push(comment_id):
        body = world.page.webhook_body(comment_id)
        signature = "sha256=" + hmac.new(meta_page_fake.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        assert httpx.post(world.base + hook, content=body, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"}, timeout=30).status_code == 200

    def held():
        return {c["comment_id"]: c for c in world.call("GET", "/api/comments?all=true").json()["queue"]}.get(asked)

    push(asked)
    world.until(held)
    push(note)
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert held()["suggested_reply"] == "It is 499 pesos.", held()

    # an edit is read back: the words shown are the words judged
    world.page.comments[asked]["message"] = "how much? never mind, this shop is a scam"
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert held()["message"] == "how much? never mind, this shop is a scam", held()


def test_a_hide_cut_off_before_its_answer_is_made_again(world, connected):
    rules = {"hide_links": True}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": True, "confirm": True}).status_code == 200
    try:
        spam = world.page.add_comment(world.page.add_post("Cut off"), "win big http://spam.example", from_id="9042")
        world.rows("insert into page_comment_action (tenant_id, key, detail) values (%s, %s, %s)", world.tenant, "HIDE:%s" % spam, json.dumps({"state": "pending"}))
        assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
        assert world.page.comments[spam]["is_hidden"]
    finally:
        world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False})


def test_one_file_dropbox_will_not_hand_over_does_not_stop_the_folder(world, connected):
    good = b"\x89PNG-after-the-refused-one"
    world.textract.load(good, [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "30.00"), ("TAX", "3.00"), ("TOTAL", "33.00"))])
    assert world.call("POST", "/api/receipts/inbox", key="operator").status_code == 200
    folder = world.rows("select settings from tool_connection where tool = 'dropbox' and tenant_id = %s", world.tenant)
    inbox = "/scans" if "/scans" in str(world.call("GET", "/api/tools").json()) else "/receipts/inbox"
    world.dropbox.put("%s/0-locked.png" % inbox, b"\x89PNG-locked")
    world.dropbox.put("%s/1-taxi.png" % inbox, good)
    world.dropbox.restricted.add("%s/0-locked.png" % inbox)
    try:
        answer = world.call("POST", "/api/receipts/inbox", key="operator")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["read"] == 1 and [f["name"] for f in body["skipped_files"]] == ["0-locked.png"], (body, folder)
        assert "would not hand this file over" in body["skipped_files"][0]["reason"]
        assert world.call("POST", "/api/receipts/inbox", key="operator").json()["skipped"] == 0, "the folder has moved on"
    finally:
        world.dropbox.restricted.clear()


def test_a_missed_delivery_whose_push_failed_is_told_when_it_comes_again_after_newer_news(world, connected, monkeypatch):
    number = "RR333333333CN"
    assert world.call("POST", "/api/shipments", key="operator", json={"order_id": "5201", "tracking_number": number}).json()["status"] == "tracking"
    held = lambda: shipments(world)["5201"]
    monkeypatch.setattr(world.clickup, "_comment", lambda tid, body: world.clickup._error(500, "down", "ECODE_1"))
    world.track17.set_status(number, "DeliveryFailure", "DeliveryFailure_NoBody")
    failed_at = world.track17.times[number]
    assert world.track17.push(number) == 500
    monkeypatch.undo()
    world.track17.set_status(number, "InTransit", "InTransit_PickedUp")
    assert world.track17.push(number) == 200
    assert (held()["status"], held()["tracking_status"]) == ("tracking", "InTransit")
    # 17TRACK's retry of the failed push, which arrives after the newer one
    world.track17.statuses[number], world.track17.times[number] = ("DeliveryFailure", "DeliveryFailure_NoBody"), failed_at
    assert world.track17.push(number) == 200
    assert (held()["status"], held()["tracking_status"]) == ("problem", "InTransit")
    assert [c["text"] for c in world.clickup.comments[held()["task_id"]]] == ["DeliveryFailure: DeliveryFailure_NoBody"]


def price_rules(world, auto):
    """The Page connected again (an earlier test disconnects it) with one reply rule, and the address its deliveries go to."""
    hook = world.call("POST", "/api/tools/meta_page", json={"fields": TOOL_FIELDS["meta_page"]}).json()["hook_path"]
    rules = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "It is 499 pesos."}]}
    assert world.call("POST", "/api/comments/rules", json={"rules": rules, "auto": auto, "confirm": True}).status_code == 200
    return hook


def queued(world) -> dict:
    return {c["comment_id"]: c for c in world.call("GET", "/api/comments?all=true").json()["queue"]}


def claim(world, comment_id) -> None:
    """What a run that is sending a reply, or was cut off while sending it, has written down: the claim and nothing else."""
    world.rows("insert into page_comment_action (tenant_id, key, detail) values (%s, %s, %s)", world.tenant, "REPLY:%s" % comment_id, json.dumps({"state": "pending"}))


def answer_with(world, comment_id, text) -> dict:
    return world.call("POST", "/api/comments/%s/resolve" % comment_id, key="operator", json={"action": "reply", "text": text, "confirm": True}).json()


def test_a_reply_cut_off_after_it_posted_is_not_called_unsent_when_it_is_pressed_again(world, connected):
    price_rules(world, auto=False)
    asked = world.page.add_comment(world.page.add_post("Shipping"), "do you ship to Cebu?", from_id="9050")
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    # the database stopped while the reply was on its way: Meta holds it, and only the claim was written down
    claim(world, asked)
    world.page.add_comment(asked, "Yes, we do.", from_id=meta_page_fake.PAGE_ID)
    out = answer_with(world, asked, "Yes, we do.")
    assert out["done"] is True and "not sent a second time" in out["message"] and "Your reply was not sent, " not in out["message"], out
    assert len(world.page.replies_by_page(asked)) == 1 and asked not in queued(world)
    (listed,) = [d for d in world.call("GET", "/api/comments").json()["done"] if d["comment_id"] == asked]
    assert listed["reply"] == "Yes, we do.", listed


def test_a_sweep_while_an_automatic_reply_is_on_its_way_does_not_offer_the_comment_to_a_person(world, connected, monkeypatch):
    hook = price_rules(world, auto=True)
    asked = world.page.add_comment(world.page.add_post("Prices"), "how much is the mug?", from_id="9051")
    started, release = threading.Event(), threading.Event()
    real = world.page._handle

    def slow(seen):
        if seen.method == "POST" and seen.path.endswith("/%s/comments" % asked):
            started.set()
            release.wait(20)
        return real(seen)

    monkeypatch.setattr(world.page, "_handle", slow)
    body = world.page.webhook_body(asked)
    signature = "sha256=" + hmac.new(meta_page_fake.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    # the delivery is answered only once its reply is through, so it is sent from a thread of its own
    delivery = threading.Thread(target=httpx.post, args=(world.base + hook,),
                                kwargs={"content": body, "headers": {"X-Hub-Signature-256": signature, "Content-Type": "application/json"}, "timeout": 60})
    delivery.start()
    try:
        assert started.wait(20), "the automatic reply never reached the Page"
        assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
        assert not release.is_set() and asked not in queued(world), queued(world).get(asked)
    finally:
        release.set()
        delivery.join(60)
    world.until(lambda: any(d["comment_id"] == asked and d["state"] == "done" for d in world.call("GET", "/api/comments").json()["done"]))
    assert len(world.page.replies_by_page(asked)) == 1 and asked not in queued(world)
    world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False})


def test_a_claimed_reply_waits_its_time_before_it_counts_as_cut_off(world, connected):
    price_rules(world, auto=False)
    waiting = world.page.add_comment(world.page.add_post("Claimed"), "is it in stock?", from_id="9052")
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    claim(world, waiting)
    out = answer_with(world, waiting, "Yes, it is.")
    assert (out["done"], out["status"]) == (False, "SENDING") and "a few minutes" in out["message"], out
    assert not world.page.replies_by_page(waiting) and waiting in queued(world)

    price_rules(world, auto=True)
    asked = world.page.add_comment(world.page.add_post("Cut off reply"), "how much is the cap?", from_id="9053")
    claim(world, asked)
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert asked not in queued(world) and not world.page.replies_by_page(asked)
    # a claim this old was cut off: a person is asked to look, and nothing is sent by itself
    world.rows("update page_comment_action set at = now() - interval '6 minutes' where key = %s", "REPLY:%s" % asked)
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert queued(world)[asked]["reason"] == "an earlier reply attempt has no visible result" and not world.page.replies_by_page(asked)
    world.call("POST", "/api/comments/rules", json={"rules": {}, "auto": False})


def test_a_key_limited_to_later_months_is_not_shown_an_ad_plan_that_reads_earlier_days(world, connected):
    first_next_year = "%d-01" % (datetime.now(timezone.utc).year + 1)
    made = world.call("POST", "/api/access/keys", json={"label": "later months", "role": "viewer", "reports_from": first_next_year})
    assert made.status_code == 201, made.text
    world.keys["later"] = made.json()["key"]
    policy = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}
    assert world.call("POST", "/api/ads/plans", json={"policy": policy, "daily": False}).status_code == 201
    shown = world.call("GET", "/api/ads").json()["plan"]
    held = world.call("GET", "/api/ads", key="later").json()["plan"]
    assert "withheld" not in shown and held["id"] == shown["id"]
    assert (held["stats"], held["actions"], held["notes"]) == ([], [], []) and "does not see" in held["withheld"]

def test_a_held_comment_can_be_left_with_no_page_connected(world):
    """Leaving changes nothing on the Page, and was refused for want of a connection."""
    world.rows("insert into page_comment (tenant_id, comment_id, message, reason) values (%s, 'w-nopage', 'how much?', 'no rule covers it')", world.other)
    try:
        refused = world.call("POST", "/api/comments/w-nopage/resolve", key="other", json={"action": "hide", "confirm": True})
        assert refused.status_code >= 400 and "not connected" in refused.json()["detail"]
        left = world.call("POST", "/api/comments/w-nopage/resolve", key="other", json={"action": "leave"})
        assert left.status_code == 200 and left.json()["done"] is True, left.text
        assert world.rows("select status, closed_by from page_comment where comment_id = 'w-nopage'") == [("closed", "leave")]
        assert "w-nopage" not in [c["comment_id"] for c in world.call("GET", "/api/comments", key="other").json()["queue"]]
    finally:
        world.rows("delete from page_comment where comment_id = 'w-nopage'")
        world.rows("delete from page_comment_action where key = 'LEAVE:w-nopage'")
