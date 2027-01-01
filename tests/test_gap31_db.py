"""The gaps the thirty-first review round found: a slow piece of work writing back onto something a person changed while it ran.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback. "While it ran" is not
timed: the stand-in does the person's change inside the request the slow work is waiting on, and then answers it.
"""
from __future__ import annotations

import os
import sys
import uuid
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

from app.connectors import textract_fake  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap31") / "app.log")
    yield made
    made.stop()


def connect(world, tool: str, **changed) -> None:
    answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": {**TOOL_FIELDS[tool], **changed}})
    assert answer.status_code == 201, (tool, answer.text)


@pytest.fixture(scope="module")
def connected(world):
    hooks = {}
    for tool, fields in TOOL_FIELDS.items():
        answer = world.call("POST", "/api/tools/%s" % tool, json={"fields": fields})
        assert answer.status_code == 201, (tool, answer.text)
        hooks[tool] = answer.json()["hook_path"]
    world.track17.webhook_url = world.base + hooks["track17"]
    return hooks


def during(monkeypatch, fake, wanted, change) -> list:
    """The first request `wanted(seen)` picks out is answered only after `change()` has run. Returns what `change` gave, once it has."""
    real, done = fake._handle, []

    def handle(seen):
        if not done and wanted(seen):
            done.append(None)
            done[0] = change()
        return real(seen)

    monkeypatch.setattr(fake, "_handle", handle)
    return done


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


# ---------------------------------------------------------------------------------------------- a shipment corrected while it is being worked on
def follow(world, order_id: str, number: str, **more) -> httpx.Response:
    return world.call("POST", "/api/shipments", key="operator", json={"order_id": order_id, "tracking_number": number, **more})


def row(world, order_id: str) -> dict:
    return next(s for s in world.call("GET", "/api/shipments").json()["shipments"] if s["order_id"] == order_id)


def told(world, email: str) -> list[str]:
    return [e["properties"]["tracking_number"] for e in world.klaviyo.events if e["metric"] == "Order Shipped" and e["profile"].lower().endswith(email)]


def test_a_number_corrected_while_a_run_is_going_is_sent_and_said_as_saved(world, connected, monkeypatch):
    email = "first@example.test"
    first, second, third = "1Z999AA15001000001", "1Z999AA15001000002", "1Z999AA15001000003"
    assert follow(world, "5001", first, email=email).json()["status"] == "tracking"
    inner = during(monkeypatch, world.track17, lambda seen: second.encode() in seen.body, lambda: follow(world, "5001", third, was=second))
    outer = follow(world, "5001", second, was=first)
    assert outer.status_code == 200, outer.text
    # the second save is kept, so it is not answered as a refusal
    answer = inner[0]
    assert answer.status_code == 200 and answer.json()["status"] == "pending", answer.text
    assert answer.json()["note"] == "A run for this order is still going, so this is sent when it ends."
    # and the run that was going sends it: nothing is left saying "tracking" for a number nothing follows
    assert third in world.track17.registered, world.track17.registered.keys()
    held = row(world, "5001")
    assert (held["tracking_number"], held["status"], held["customer_told"]) == (third, "tracking", True), held
    assert told(world, email)[-1] == third
    assert outer.json()["status"] == "tracking", outer.text


def test_a_delivery_of_the_old_number_does_not_mark_the_corrected_one(world, connected, monkeypatch):
    first, second = "1Z999AA15002000001", "1Z999AA15002000002"
    assert follow(world, "5002", first, email="second@example.test").json()["status"] == "tracking"
    world.track17.statuses[first] = ("Delivered", "Delivered_Other")
    inner = during(monkeypatch, world.klaviyo, lambda seen: b"Order Delivered" in seen.body, lambda: follow(world, "5002", second, was=first))
    assert world.track17.push(first) == 200
    assert inner[0].status_code == 200, inner[0].text
    held = row(world, "5002")
    assert (held["tracking_number"], held["status"], held["tracking_status"], held["delivered_at"]) == (second, "pending", None, None), held
    put(world, "update shipment set updated_at = now() - interval '2 minutes' where order_id = '5002'")
    world.tick()
    world.until(lambda: row(world, "5002")["status"] == "tracking")
    assert second in world.track17.registered


def test_a_push_for_a_number_that_was_replaced_and_not_yet_sent_is_ignored(world, connected):
    first, second = "1Z999AA15003000001", "1Z999AA15003000002"
    assert follow(world, "5003", first).json()["status"] == "tracking"
    # saved, and the run that sends it has not come yet
    put(world, "update shipment set tracking_number = %s, status = 'pending', tracking_status = null where order_id = '5003'", second)
    world.track17.statuses[first] = ("Delivered", "Delivered_Other")
    assert world.track17.push(first) == 200
    held = row(world, "5003")
    assert (held["status"], held["delivered_at"]) == ("pending", None), held


# ---------------------------------------------------------------------------------------------- a tool connected again while its work is being done
def receipt_file(world, folder: str, name: str, total: str = "1.00") -> bytes:
    image = b"\x89PNG-" + name.encode()
    world.textract.load(image, [textract_fake.field("SUBTOTAL", total), textract_fake.field("TOTAL", total)])
    world.dropbox.put("%s/%s" % (folder, name), image)
    return image


def read_folder(world) -> dict:
    answer = world.call("POST", "/api/receipts/inbox", key="operator")
    assert answer.status_code == 200, answer.text
    return answer.json()


def names(world) -> set[str]:
    return {r["name"] for r in world.call("GET", "/api/receipts").json()["receipts"]}


def tool(world, name: str) -> dict:
    return next(t["connected"] for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == name)


def settings(world, name: str) -> dict:
    return put(world, "select settings from tool_connection where tool = %s", name)[0][0]


def test_a_folder_changed_while_it_is_being_read_is_not_read_from_then_on(world, connected, monkeypatch):
    connect(world, "dropbox", inbox_folder="/r31/scans", filed_folder="/r31/filed")
    receipt_file(world, "/r31/scans", "scan-one.png")
    receipt_file(world, "/r31/scans", "scan-two.png", "2.00")
    new = {"inbox_folder": "/r31/mail", "filed_folder": "/r31/mail-filed"}
    during(monkeypatch, world.textract, lambda seen: True, lambda: connect(world, "dropbox", **new))
    assert read_folder(world)["read"] == 1, "a folder that was just replaced is not read further"
    monkeypatch.undo()
    assert settings(world, "dropbox") == {}, "where the old folder was read to is not kept on the new one"
    receipt_file(world, "/r31/mail", "mail.png", "3.00")
    receipt_file(world, "/r31/scans", "scan-after.png", "4.00")
    assert read_folder(world)["read"] == 1
    assert "mail.png" in names(world) and "scan-after.png" not in names(world)


def test_a_run_that_fails_after_its_connection_was_replaced_says_nothing_on_the_new_one(world, connected, monkeypatch):
    connect(world, "dropbox", inbox_folder="/r31/keys", filed_folder="/r31/keys-filed")
    receipt_file(world, "/r31/keys", "key-one.png", "5.00")
    receipt_file(world, "/r31/keys", "key-two.png", "6.00")

    monkeypatch.setattr(world.dropbox, "broken", set())

    def replaced():
        # the same folder connected again: what the run that was going then meets is not a fault of the new connection
        connect(world, "dropbox", inbox_folder="/r31/keys", filed_folder="/r31/keys-filed")
        world.dropbox.broken.add("files/download")

    during(monkeypatch, world.textract, lambda seen: True, replaced)
    assert world.call("POST", "/api/receipts/inbox", key="operator").status_code == 424
    assert tool(world, "dropbox")["problem"] is None


RULES = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "Prices are on the product page."}], "hide_links": True}


def queue(world) -> set[str]:
    return {c["comment_id"] for c in world.call("GET", "/api/comments").json()["queue"]}


def another_page(world) -> None:
    """The person connects a different Page. The stand-in serves one Page at a time, so it is that one only while it is being connected."""
    held = world.page.page_id
    world.page.page_id = "2002"
    try:
        connect(world, "meta_page", page_id="2002")
    finally:
        world.page.page_id = held


def comments_of(seen) -> bool:
    return seen.method == "GET" and seen.path.endswith("/comments")


def test_a_page_replaced_while_it_is_being_read_leaves_none_of_its_comments_waiting(world, connected, monkeypatch):
    connect(world, "meta_page")
    post = world.page.add_post("Caps")
    ids = {world.page.add_comment(post, "is there a blue one?"), world.page.add_comment(post, "where is my order?", from_id="9002")}
    during(monkeypatch, world.page, comments_of, lambda: another_page(world))
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert not ids & queue(world), queue(world)
    assert tool(world, "meta_page")["account"] == "page 2002" and tool(world, "meta_page")["problem"] is None


def test_a_page_replaced_while_it_is_being_read_is_written_to_no_more(world, connected, monkeypatch):
    connect(world, "meta_page")
    assert world.call("POST", "/api/comments/rules", json={"rules": RULES, "auto": True, "confirm": True}).status_code == 200
    post = world.page.add_post("Bags")
    asked = world.page.add_comment(post, "how much is the bag?")
    during(monkeypatch, world.page, comments_of, lambda: another_page(world))
    assert world.call("POST", "/api/comments/sweep", key="operator").status_code == 200
    assert not world.page.replies_by_page(asked), "the reply went to a Page that was no longer connected"
    assert asked not in queue(world)


def test_a_failed_read_of_a_replaced_page_says_nothing_on_the_new_one(world, connected, monkeypatch):
    connect(world, "meta_page")
    world.page.add_post("Pins")

    def replaced():
        another_page(world)
        world.page.faults.append(Fault(400, {"error": {"message": "Invalid OAuth access token.", "type": "OAuthException", "code": 190}}))

    during(monkeypatch, world.page, comments_of, replaced)
    world.call("POST", "/api/comments/sweep", key="operator")
    assert tool(world, "meta_page")["problem"] is None


# ---------------------------------------------------------------------------------------------- ads
POLICY = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}
OTHER_ACCOUNT = "7654321"


@pytest.fixture(scope="module")
def ad_account(world, connected):
    connect(world, "meta_ads")
    campaign = world.call("POST", "/api/ads/campaigns", json={"name": "Spring caps", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}).json()["campaign_id"]
    adset = world.ads.add_adset(campaign, daily_budget=2000, name="Cap buyers")
    winner, loser = world.ads.add_ad(adset, name="Blue cap photo"), world.ads.add_ad(adset, name="Red cap video")
    for back in range(1, 15):
        day = (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat()
        world.ads.add_insight(winner, day, "10.00", purchases="2", value="60.00")
        world.ads.add_insight(loser, day, "10.00", purchases="0", value="0")
    return {"campaign": campaign, "adset": adset}


def another_account(world) -> None:
    connect(world, "meta_ads", ad_account_id=OTHER_ACCOUNT)


def test_a_plan_read_from_an_account_that_was_replaced_is_not_kept_as_the_new_one_s(world, ad_account, monkeypatch):
    connect(world, "meta_ads")
    during(monkeypatch, world.ads, lambda seen: seen.path.endswith("/insights"), lambda: another_account(world))
    made = world.call("POST", "/api/ads/plans", key="operator", json={"policy": POLICY})
    assert made.status_code == 422 and made.json()["detail"] == "The ad account was changed while it was being read. Make the plan again.", made.text
    assert world.call("GET", "/api/ads").json()["plan"] is None


def test_the_money_of_a_replaced_account_is_not_kept_for_the_new_one(world, ad_account, monkeypatch):
    # an account with no plan, so its money is asked for by itself
    connect(world, "meta_ads", ad_account_id="3333333")
    monkeypatch.setattr(world.ads, "currency", "EUR")

    def replaced():
        connect(world, "meta_ads", ad_account_id="4444444")

    during(monkeypatch, world.ads, lambda seen: seen.method == "GET" and seen.path.endswith("/act_3333333"), replaced)
    world.call("GET", "/api/ads")
    assert "currency" not in settings(world, "meta_ads")


def test_a_write_is_recorded_under_the_account_it_was_made_on(world, ad_account, monkeypatch):
    connect(world, "meta_ads")
    made = world.call("POST", "/api/ads/plans", key="operator", json={"policy": POLICY})
    assert made.status_code == 201, made.text
    during(monkeypatch, world.ads, lambda seen: seen.method == "POST", lambda: another_account(world))
    assert world.call("POST", "/api/ads/plans/%s/apply" % made.json()["id"], json={"confirm": True}).status_code == 200
    held = put(world, "select account from ad_write where plan_id = %s", made.json()["id"])
    assert held and {r[0] for r in held} == {"act_1234567"}, held

    monkeypatch.undo()
    connect(world, "meta_ads")
    name = "Caps %s" % uuid.uuid4().hex[:6]
    during(monkeypatch, world.ads, lambda seen: seen.method == "POST", lambda: another_account(world))
    assert world.call("POST", "/api/ads/campaigns", json={"name": name, "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}).status_code == 200
    held = put(world, "select account from ad_write where detail = %s or object_id = %s", name, name)
    assert held and {r[0] for r in held} == {"act_1234567"}, held
