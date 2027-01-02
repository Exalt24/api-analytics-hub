"""The gaps the eighth review round found in access limits, shipments, comments, ad plans, disputes and receipts, each held through the running app.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback. The tools are connected
once, and each test uses its own orders, comments and files.
"""
from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import sys
import time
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

from app.connectors import meta_page_fake, textract_fake  # noqa: E402
from automations_world import SHOPIFY_WEBHOOK_SECRET, World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS, shopify_delivery  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap8") / "app.log")
    yield made
    made.stop()


def connect(world, tool: str, fields: dict | None = None) -> httpx.Response:
    return world.call("POST", "/api/tools/%s" % tool, json={"fields": fields or TOOL_FIELDS[tool]})


@pytest.fixture(scope="module")
def connected(world):
    hooks = {}
    for tool in TOOL_FIELDS:
        answer = connect(world, tool)
        assert answer.status_code == 201, (tool, answer.text)
        hooks[tool] = answer.json()["hook_path"]
    world.track17.webhook_url = world.base + hooks["track17"]
    return hooks


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


# ---------------------------------------------------------------------------------------------- access limits
def make_key(world, label: str, role: str = "viewer", key: str = "admin", **limits) -> str:
    answer = world.call("POST", "/api/access/keys", key=key, json={"label": label, "role": role, **limits})
    assert answer.status_code == 201, answer.text
    world.keys[label] = answer.json()["key"]
    return label


def test_a_key_limited_to_a_later_month_is_given_no_earlier_figure_anywhere(world):
    today = datetime.now(timezone.utc).date()
    first = today.replace(day=1)
    earlier = first - timedelta(days=1)
    for day, sales in ((earlier, 111), (today, 222)):
        put(world, "insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s, %s, 'gross_sales', %s, %s, 'USD')",
            world.tenant, world.store, day, sales)
        for n, name in enumerate(("visit", "buy")):
            put(world, "insert into tracked_event (tenant_id, event_id, name, anonymous_id, occurred_at, channel) values (%s, %s, %s, %s, %s, 'direct')",
                world.tenant, uuid.uuid4().hex, name, "person-%s" % day.isoformat(), datetime(day.year, day.month, day.day, 0, n, tzinfo=timezone.utc))
    month, before = first.strftime("%Y-%m"), earlier.strftime("%Y-%m")
    limited = make_key(world, "from this month", reports_from=month)

    assert world.call("GET", "/api/me", key=limited).json()["reports_from"] == month
    everything = world.call("GET", "/api/kpis?days=90").json()
    assert {p["value_numeric"] for p in everything["points"]} == {111, 222}
    held = world.call("GET", "/api/kpis?days=90", key=limited).json()
    assert [p["value_numeric"] for p in held["points"]] == [222]
    assert held["earlier_points"] == [] and held["history_from"] >= first.isoformat()
    refused = world.call("GET", "/api/kpis?month=%s" % before, key=limited)
    assert refused.status_code == 403 and refused.json()["detail"] == "This key sees reports from a later month."
    this_month = world.call("GET", "/api/kpis?month=%s" % month, key=limited).json()
    assert this_month["earlier_points"] == [] and [p["value_numeric"] for p in this_month["points"]] == [222]

    spend = world.call("GET", "/api/reports/ad-spend?start=%s&end=%s" % (earlier, today + timedelta(days=1)), key=limited)
    assert spend.status_code == 403, spend.text
    funnel = world.call("GET", "/api/events/funnel?steps=visit,buy&days=90", key=limited).json()
    assert funnel["steps"][0]["people"] == 1, funnel


def test_a_limited_admin_key_makes_no_key_wider_than_itself(world):
    last = (datetime.now(timezone.utc).date() + timedelta(days=10)).isoformat()
    contractor = make_key(world, "contractor", role="admin", stops_on=last, downloads=False, reports_from="2030-01")
    wider = (
        {}, {"downloads": False, "reports_from": "2030-01"}, {"stops_on": last, "reports_from": "2030-01"}, {"stops_on": last, "downloads": False},
        {"stops_on": (datetime.now(timezone.utc).date() + timedelta(days=11)).isoformat(), "downloads": False, "reports_from": "2030-01"},
        {"stops_on": last, "downloads": False, "reports_from": "2029-12"},
    )
    for limits in wider:
        answer = world.call("POST", "/api/access/keys", key=contractor, json={"label": "escaped", "role": "admin", **limits})
        assert answer.status_code == 422 and "your key" in answer.json()["detail"].lower(), (limits, answer.text)
    assert world.rows("select count(*) from api_key where label = 'escaped'")[0][0] == 0
    make_key(world, "as narrow", key=contractor, stops_on=last, downloads=False, reports_from="2030-02")


# ---------------------------------------------------------------------------------------------- shipments
def follow(world, order_id: str, number: str, **more) -> httpx.Response:
    return world.call("POST", "/api/shipments", key="operator", json={"order_id": order_id, "tracking_number": number, **more})


def rows(world) -> dict:
    return {s["order_id"]: s for s in world.call("GET", "/api/shipments").json()["shipments"]}


def told(world, email: str) -> list[str]:
    return [e["properties"]["tracking_number"] for e in world.klaviyo.events if e["metric"] == "Order Shipped" and e["profile"].lower().endswith(email)]


def test_a_corrected_tracking_number_reaches_the_customer_or_the_row_says_it_did_not(world, connected):
    email = "three@example.test"
    assert follow(world, "3001", "RR111111111CN", email=email).json()["status"] == "tracking"
    # typed again as a new order, a different number is refused: it would wipe the first one's record
    again = follow(world, "3001", "RR111111112CN")
    assert again.status_code == 409 and "already followed with number RR111111111CN" in again.json()["detail"], again.text
    assert follow(world, "3001", "RR111111112CN", was="RR111111111CN").status_code == 200
    assert told(world, email) == ["RR111111111CN", "RR111111112CN"]
    row = rows(world)["3001"]
    assert row["customer_told"] and row["told_number"] == "RR111111112CN"
    # corrected back: the customer last heard the other number, so is told again
    assert follow(world, "3001", "RR111111111CN", was="RR111111112CN").status_code == 200
    assert told(world, email)[-1] == "RR111111111CN" and len(told(world, email)) == 3
    # corrected to a number 17TRACK refuses: nothing is sent, and the row does not claim the customer has it
    assert follow(world, "3001", "ZZ99999999", was="RR111111111CN").json()["status"] == "needs_fix"
    row = rows(world)["3001"]
    assert len(told(world, email)) == 3 and not row["customer_told"] and row["told_number"] == "RR111111111CN"


def test_a_corrected_email_is_saved_and_the_new_address_is_told(world, connected):
    assert follow(world, "3002", "RR222222222CN", email="tpyo@example.test").json()["status"] == "tracking"
    again = follow(world, "3002", "RR222222222CN", email="typo@example.test")
    assert again.status_code == 200 and again.json()["status"] != "unchanged", again.text
    assert told(world, "typo@example.test") == ["RR222222222CN"]
    assert follow(world, "3002", "RR222222222CN", email="typo@example.test").json()["status"] == "unchanged"
    assert follow(world, "3002", "RR222222222CN").json()["status"] == "unchanged"


def test_an_order_number_with_and_without_the_hash_is_one_order(world, connected):
    email = "hash@example.test"
    assert follow(world, "2001", "RR333333333CN", email=email).json()["status"] == "tracking"
    second = follow(world, "#2001", "RR333333333CN", email=email)
    assert second.status_code == 200 and second.json() == {"order_id": "2001", "status": "unchanged"}, second.text
    assert [k for k in rows(world) if k.lstrip("#") == "2001"] == ["2001"] and len(told(world, email)) == 1


def fulfillment(world, fulfillment_id: int, name: str, order_id: int, number: str, email: str, topic: str = "fulfillments/create") -> None:
    body = {"id": fulfillment_id, "name": name, "order_id": order_id, "status": "success", "tracking_number": number, "email": email, "line_items": [{"title": "Mug"}]}
    answer = shopify_delivery(world, topic, body, "w-%s" % uuid.uuid4().hex)
    assert answer.status_code == 200, answer.text


def test_a_shopify_fulfillment_is_listed_under_the_number_the_shop_uses(world, connected):
    email = "shop@example.test"
    fulfillment(world, 71, "#2501.1", 6112233445566, "RR444444444CN", email)
    world.until(lambda: rows(world).get("#2501", {}).get("task_id"))
    assert "6112233445566" not in rows(world)
    assert follow(world, "2501", "RR444444444CN").json()["status"] == "unchanged"
    # a second parcel of the same order is its own row, and an update of the first one changes nothing and tells nobody again
    fulfillment(world, 72, "#2501.2", 6112233445566, "RR555555555CN", email)
    world.until(lambda: rows(world).get("#2501.2", {}).get("task_id"))
    fulfillment(world, 71, "#2501.1", 6112233445566, "RR444444444CN", email, "fulfillments/update")
    time.sleep(1.5)
    assert rows(world)["#2501"]["tracking_number"] == "RR444444444CN" and told(world, email) == ["RR444444444CN", "RR555555555CN"]


def test_an_order_followed_under_shopifys_own_id_is_renamed_and_not_followed_twice(world, connected):
    email = "legacy@example.test"
    assert follow(world, "6999999999999", "RR666666666CN", email=email).json()["status"] == "tracking"
    fulfillment(world, 81, "#2601.1", 6999999999999, "RR666666666CN", email, "fulfillments/update")
    world.until(lambda: "#2601" in rows(world))
    assert "6999999999999" not in rows(world) and len(told(world, email)) == 1


def test_a_shipment_can_be_removed_and_followed_again_without_telling_twice(world, connected):
    email = "gone@example.test"
    assert follow(world, "4001", "RR777777777CN", email=email).json()["status"] == "tracking"
    assert world.call("POST", "/api/shipments/remove", key="viewer", json={"order_id": "4001"}).status_code == 403
    removed = world.call("POST", "/api/shipments/remove", key="operator", json={"order_id": "4001"})
    assert removed.status_code == 200, removed.text
    assert "4001" not in rows(world)
    assert world.call("POST", "/api/shipments/remove", key="operator", json={"order_id": "4001"}).status_code == 404
    world.track17.set_status("RR777777777CN", "Delivered", "Delivered_Other")
    assert world.track17.push("RR777777777CN") == 200
    assert world.rows("select status, removed_at is not null from shipment where order_id = '4001'") == [("tracking", True)]
    assert world.rows("select email from shipment where order_id = '4001'") == [(None,)], "removing an order erases the customer's address"
    assert follow(world, "4001", "RR777777777CN", email=email).json()["status"] == "tracking"
    assert "4001" in rows(world) and len(told(world, email)) == 1


def test_an_edit_made_on_an_old_screen_does_not_undo_a_newer_number(world, connected):
    email = "stale@example.test"
    assert follow(world, "4101", "RR111111141CN", email=email).json()["status"] == "tracking"
    assert follow(world, "4101", "RR222222241CN", was="RR111111141CN").json()["status"] == "tracking"
    old = follow(world, "4101", "RR111111141CN", email="other@example.test", was="RR111111141CN")
    assert old.status_code == 409 and old.json()["detail"] == "Order 4101 was changed since you saw it. Check it and save again.", old.text
    assert rows(world)["4101"]["tracking_number"] == "RR222222241CN" and not told(world, "other@example.test")


def test_an_edit_made_on_an_old_screen_does_not_bring_back_a_removed_order(world, connected):
    assert follow(world, "4102", "RR111111142CN").json()["status"] == "tracking"
    assert world.call("POST", "/api/shipments/remove", key="operator", json={"order_id": "4102"}).status_code == 200
    old = follow(world, "4102", "RR111111142CN", was="RR111111142CN")
    assert old.status_code == 409 and "was removed since you saw it" in old.json()["detail"], old.text
    assert "4102" not in rows(world)


def test_a_carrier_17track_cannot_tell_is_asked_for_and_then_taken(world, connected):
    first = follow(world, "4002", "CARRIER12345").json()
    assert first["status"] == "needs_fix" and first["note"] == "17TRACK cannot tell which carrier this is. Add its carrier code on this order: type the carrier's name in the code box and pick it.", first
    assert rows(world)["4002"]["needs"] == "carrier"
    second = follow(world, "4002", "CARRIER12345", carrier=3011)
    assert second.json()["status"] == "tracking", second.text
    assert world.track17.registered["CARRIER12345"]["carrier"] == 3011 and rows(world)["4002"]["needs"] is None


def test_a_refused_key_and_a_service_that_is_down_are_said_in_words(world, connected, monkeypatch):
    monkeypatch.setattr(world.track17, "key", "a-new-key")
    refused = follow(world, "4003", "RR888888888CN").json()
    assert refused["note"] == "17TRACK refused the key. Replace it under Connected tools.", refused
    assert rows(world)["4003"]["note"] == refused["note"]
    monkeypatch.undo()
    from app.connectors.fake_http import Fault

    world.track17.faults.extend([Fault(503, {"code": 503})] * 8)
    down = follow(world, "4004", "RR999999998CN").json()
    world.track17.faults.clear()
    assert down["note"] == "17TRACK could not be reached. It will be tried again.", down


# ---------------------------------------------------------------------------------------------- connected tools
def test_two_people_connecting_a_tool_at_once_get_one_connection_and_one_webhook(world, connected, monkeypatch):
    assert world.call("POST", "/api/tools/clickup/disconnect").status_code == 200
    world.clickup.webhooks.clear()
    real = world.clickup.answer

    def slow(seen):
        time.sleep(0.4)
        return real(seen)

    monkeypatch.setattr(world.clickup, "answer", slow)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: connect(world, "clickup"), range(2)))
    assert [a.status_code for a in answers] == [201, 201], [a.text for a in answers]
    assert len(world.clickup.webhooks) == 1
    assert world.rows("select count(*) from tool_connection where tool = 'clickup'")[0][0] == 1


# ---------------------------------------------------------------------------------------------- receipts
def upload(world, name: str, data: bytes) -> httpx.Response:
    return world.call("POST", "/api/receipts", key="operator", json={"name": name, "content_base64": base64.b64encode(data).decode()})


def figures(*pairs, currency: str | None = None) -> list[dict]:
    return [textract_fake.field(k, v, currency=currency) for k, v in pairs]


def receipts_listed(world) -> dict:
    return {r["name"]: r for r in world.call("GET", "/api/receipts").json()["receipts"]}


def test_a_receipt_shows_who_when_and_in_which_money(world, connected):
    image = b"\x89PNG-vendor"
    world.textract.load(image, figures(("SUBTOTAL", "10.00"), ("TOTAL", "10.00"), currency="EUR")
                        + [textract_fake.field("VENDOR_NAME", "Cafe Uno"), textract_fake.field("INVOICE_RECEIPT_DATE", "2026-12-24")])
    row = upload(world, "uno.png", image).json()
    assert (row["vendor"], row["receipt_date"], row["currency"]) == ("Cafe Uno", "2026-12-24", "EUR"), row
    assert row["readable"] is True


def test_a_file_in_the_folder_that_could_not_be_read_is_not_counted_as_read(world, connected):
    world.textract.load(b"\x89PNG-good-one", figures(("SUBTOTAL", "10.00"), ("TOTAL", "10.00")))
    assert world.call("POST", "/api/receipts/inbox", key="operator").status_code == 200
    world.dropbox.put("/receipts/inbox/good.png", b"\x89PNG-good-one")
    world.dropbox.put("/receipts/inbox/blurry.png", b"\x89PNG-nothing-on-it")
    answer = world.call("POST", "/api/receipts/inbox", key="operator").json()
    assert (answer["read"], answer["unreadable"], answer["already_read"]) == (1, 1, 0), answer


def test_an_unreadable_file_is_said_and_a_receipt_can_be_corrected_and_removed(world, connected):
    unread = upload(world, "blur.png", b"\x89PNG-nothing-on-it").json()
    assert unread["readable"] is False and unread["problems"] == ["the reader could not read this file"], unread

    image = b"\x89PNG-misread"
    world.textract.load(image, figures(("SUBTOTAL", "80.00"), ("TAX", "6.00"), ("TOTAL", "180.00")))
    row = upload(world, "misread.png", image).json()
    assert row["status"] == "needs_review"
    path = "/api/receipts/%s" % row["id"]
    assert world.call("POST", path + "/edit", key="viewer", json={"figures": {"TOTAL": "86.00"}}).status_code == 403
    assert world.call("POST", path + "/edit", key="other", json={"figures": {"TOTAL": "86.00"}}).status_code == 404
    bad = world.call("POST", path + "/edit", key="operator", json={"figures": {"TOTAL": "eighty"}})
    assert bad.status_code == 422 and bad.json()["detail"] == "Total: write an amount like 86.00.", bad.text
    fixed = world.call("POST", path + "/edit", key="operator", json={"figures": {"TOTAL": "86.00"}, "vendor": "Taxi Co", "receipt_date": "2026-12-20", "currency": "USD"})
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["status"] == "ok" and fixed.json()["problems"] == [] and fixed.json()["fields"]["TOTAL"]["amount"] == "86.00" and fixed.json()["vendor"] == "Taxi Co"
    old = world.call("POST", path + "/confirm", key="operator", json={"seen": {"SUBTOTAL": "80.00", "TAX": "6.00", "TOTAL": "180.00"}})
    assert old.status_code == 409 and old.json()["detail"] == "These figures were changed since you saw them. Check them again.", old.text
    seen = {kind: f["amount"] for kind, f in fixed.json()["fields"].items()}
    assert world.call("POST", path + "/confirm", key="operator", json={"seen": seen}).status_code == 200
    assert world.call("POST", path + "/remove", key="operator").status_code == 200
    assert "misread.png" not in receipts_listed(world)
    assert world.call("POST", path + "/remove", key="operator").status_code == 404
    back = upload(world, "misread.png", image).json()
    assert not back.get("already_read") and back["fields"]["TOTAL"]["amount"] == "180.00" and "misread.png" in receipts_listed(world)


def test_a_file_the_folder_cannot_take_is_named_with_why(world, connected):
    world.dropbox.put("/receipts/inbox/photo.heic", b"heic-bytes")
    world.dropbox.put("/receipts/inbox/huge.jpg", b"j" * (5 * 1024 * 1024 + 1))
    answer = world.call("POST", "/api/receipts/inbox", key="operator").json()
    why = {s["name"]: s["reason"] for s in answer["skipped_files"]}
    assert why == {"photo.heic": "This kind of file cannot be read. Send a PNG, JPEG, TIFF or PDF.", "huge.jpg": "It is over 5 MB."}, answer
    assert world.call("POST", "/api/receipts/inbox", key="operator").json()["skipped"] == 0
    listed = world.call("GET", "/api/receipts").json()["skipped"]
    assert {s["name"] for s in listed} == {"photo.heic", "huge.jpg"}
    one = listed[0]
    assert world.call("POST", "/api/receipts/skipped/%s/dismiss" % one["id"], key="operator").status_code == 200
    assert one["name"] not in {s["name"] for s in world.call("GET", "/api/receipts").json()["skipped"]}


def test_the_same_receipt_uploaded_twice_at_once_is_one_row_and_one_filed_copy(world, connected, monkeypatch):
    image = b"\x89PNG-twice"
    world.textract.load(image, figures(("SUBTOTAL", "1.00"), ("TOTAL", "1.00")))
    real = world.textract.answer

    def slow(seen):
        time.sleep(0.5)
        return real(seen)

    monkeypatch.setattr(world.textract, "answer", slow)
    before = len(world.dropbox.files)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: upload(world, "twice.png", image), range(2)))
    assert [a.status_code for a in answers] == [200, 200], [a.text for a in answers]
    assert sorted(bool(a.json().get("already_read")) for a in answers) == [False, True]
    assert len(world.dropbox.files) == before + 1, list(world.dropbox.files)


# ---------------------------------------------------------------------------------------------- page comments
RULES = {"reply_rules": [{"name": "price", "keywords": ["how much"], "reply": "Prices are on the product page."}], "hide_links": True}


def rules(world, auto: bool) -> None:
    answer = world.call("POST", "/api/comments/rules", json={"rules": RULES, "auto": auto, "confirm": auto})
    assert answer.status_code == 200, answer.text


def queue(world) -> dict:
    return {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}


def resolve(world, comment_id: str, action: str, text: str | None = None) -> dict:
    answer = world.call("POST", "/api/comments/%s/resolve" % comment_id, key="operator", json={"action": action, "text": text, "confirm": True})
    assert answer.status_code == 200, answer.text
    return answer.json()


def sweep(world) -> dict:
    answer = world.call("POST", "/api/comments/sweep", key="operator")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_comment_answered_automatically_leaves_the_queue_and_what_was_written_is_listed(world, connected):
    rules(world, False)
    post = world.page.add_post("Caps")
    price = world.page.add_comment(post, "how much is the cap?")
    spam = world.page.add_comment(post, "win http://spam.example", from_id="9002")
    sweep(world)
    assert {price, spam} <= set(queue(world))
    rules(world, True)
    sweep(world)
    assert price not in queue(world) and spam not in queue(world)
    done = {(d["action"], d["comment_id"]): d for d in world.call("GET", "/api/comments").json()["done"]}
    replied, hidden = done[("REPLY", price)], done[("HIDE", spam)]
    assert replied["state"] == "done" and replied["message"] == "how much is the cap?" and replied["reply"] == "Prices are on the product page.", replied
    assert hidden["message"] == "win http://spam.example", hidden

    assert world.call("POST", "/api/comments/%s/unhide" % spam, key="viewer", json={"confirm": True}).status_code == 403
    assert world.call("POST", "/api/comments/%s/unhide" % spam, key="operator", json={}).json()["dry_run"] is True and world.page.comments[spam]["is_hidden"]
    shown = world.call("POST", "/api/comments/%s/unhide" % spam, key="operator", json={"confirm": True})
    assert shown.status_code == 200 and not world.page.comments[spam]["is_hidden"], shown.text
    sweep(world)
    assert not world.page.comments[spam]["is_hidden"], "a comment a person showed again is not hidden by the next reading"
    assert world.call("POST", "/api/comments/%s/unhide" % price, key="operator", json={"confirm": True}).status_code == 404
    rules(world, False)


def test_a_reply_that_is_not_posted_is_said_so_and_the_comment_stays(world, connected):
    rules(world, False)
    post = world.page.add_post("Bags")
    price = world.page.add_comment(post, "how much is the bag?")
    sweep(world)
    # answered automatically while it was still on a person's screen
    put(world, "insert into page_comment_action (tenant_id, key, detail) values (%s, %s, %s::jsonb)", world.tenant, "REPLY:" + price, json.dumps({"state": "done"}))
    out = resolve(world, price, "reply", "My own words")
    assert out["done"] is False and out["message"] == "Not posted: this comment was already answered. Your reply was not sent.", out
    assert price in queue(world) and not world.page.replies_by_page(price)
    assert resolve(world, price, "leave")["done"] is True and price not in queue(world)


def test_a_refused_reply_or_hide_says_why_stays_and_can_be_done_once_fixed(world, connected, monkeypatch):
    rules(world, False)
    post = world.page.add_post("Pins")
    price = world.page.add_comment(post, "how much is the pin?")
    spam = world.page.add_comment(post, "free http://spam.example", from_id="9002")
    sweep(world)
    refused = world.page._error(200, "(#200) Requires pages_manage_engagement permission to manage the object")
    monkeypatch.setattr(world.page, "_create", lambda object_id, form: refused)
    monkeypatch.setattr(world.page, "_update", lambda cid, form: refused)
    for comment, action, word in ((price, "reply", "reply was not posted"), (spam, "hide", "comment was not hidden")):
        for _ in range(2):
            out = resolve(world, comment, action, "Twelve dollars.")
            assert out["done"] is False and word in out["message"] and "pages_manage_engagement" in out["message"] and "HTTP" not in out["message"], out
            assert comment in queue(world)
    monkeypatch.undo()
    assert resolve(world, price, "reply", "Twelve dollars.")["done"] is True and len(world.page.replies_by_page(price)) == 1
    assert resolve(world, spam, "hide")["done"] is True and world.page.comments[spam]["is_hidden"]


def test_an_automatic_reply_that_is_refused_is_queued_with_why(world, connected, monkeypatch):
    rules(world, True)
    post = world.page.add_post("Hats")
    price = world.page.add_comment(post, "how much is the hat?")
    refused = world.page._error(200, "(#200) Requires pages_manage_engagement permission to manage the object")
    monkeypatch.setattr(world.page, "_create", lambda object_id, form: refused)
    body = world.page.webhook_body(price)
    signature = "sha256=" + hmac.new(meta_page_fake.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    pushed = httpx.post(world.base + connected["meta_page"], content=body, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"}, timeout=30)
    assert pushed.status_code == 200, pushed.text
    item = queue(world)[price]
    assert item["reason"].startswith("The automatic reply was not posted:") and "pages_manage_engagement" in item["reason"], item
    assert item["suggested_reply"] == "Prices are on the product page."
    monkeypatch.undo()
    assert resolve(world, price, "reply", item["suggested_reply"])["done"] is True and price not in queue(world)
    rules(world, False)


def test_a_comment_its_writer_removed_is_erased_here(world, connected):
    post = world.page.add_post("Scarves")
    asked = world.page.add_comment(post, "is the red one left? call me on 0900 000 0000")
    sweep(world)
    assert asked in queue(world)
    body = world.page.webhook_body(asked, verb="remove")
    signature = "sha256=" + hmac.new(meta_page_fake.APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    pushed = httpx.post(world.base + connected["meta_page"], content=body, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"}, timeout=30)
    assert pushed.status_code == 200, pushed.text
    assert asked not in queue(world)
    held = world.rows("select author, message, status, closed_by from page_comment where comment_id = %s", asked)[0]
    assert tuple(held) == (None, "(removed from the Page)", "closed", "removed from the Page"), held


# ---------------------------------------------------------------------------------------------- ads
POLICY = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}


@pytest.fixture(scope="module")
def ad_account(world, connected):
    made = world.call("POST", "/api/ads/campaigns", json={"name": "Spring caps", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}).json()
    campaign = made["campaign_id"]
    adset = world.ads.add_adset(campaign, daily_budget=2000, name="Cap buyers")
    winner, loser = world.ads.add_ad(adset, name="Blue cap photo"), world.ads.add_ad(adset, name="Red cap video")
    for back in range(1, 15):
        day = (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat()
        world.ads.add_insight(winner, day, "10.00", purchases="2", value="60.00")
        world.ads.add_insight(loser, day, "10.00", purchases="0", value="0")
    return {"campaign": campaign, "adset": adset, "winner": winner, "loser": loser}


def plan(world) -> dict:
    made = world.call("POST", "/api/ads/plans", key="operator", json={"policy": POLICY})
    assert made.status_code == 201, made.text
    return made.json()


def test_a_plan_names_the_ads_and_the_account_s_money(world, ad_account):
    made = plan(world)
    assert made["names"]["ads"][ad_account["loser"]] == "Red cap video" and made["names"]["adsets"][ad_account["adset"]] == "Cap buyers", made
    state = world.call("GET", "/api/ads").json()
    assert state["currency"] == "USD" and state["plan"]["names"] == made["names"]


def test_a_plan_whose_writes_all_fail_is_not_applied_and_says_why(world, ad_account):
    made = plan(world)
    world.ads.deny_writes = True
    refused = world.call("POST", "/api/ads/plans/%s/apply" % made["id"], json={"confirm": True}).json()
    world.ads.deny_writes = False
    assert refused["applied"] == 0 and refused["problems"] and all("ads_management" in p and "HTTP" not in p for p in refused["problems"]), refused
    state = world.call("GET", "/api/ads").json()
    assert state["plan"]["applied_at"] is None
    assert {w["outcome"] for w in state["writes"][:2]} == {"FAILED"} and "ads_management" in state["writes"][0]["detail"]
    done = world.call("POST", "/api/ads/plans/%s/apply" % made["id"], json={"confirm": True}).json()
    assert done["applied"] == 2 and done["problems"] == [] and world.ads.ads[ad_account["loser"]]["status"] == "PAUSED", done
    assert world.call("GET", "/api/ads").json()["plan"]["applied_at"]


def test_the_campaign_list_shows_what_is_so_now(world, ad_account):
    plan(world)

    def now() -> dict:
        return {c["name"]: c for c in world.call("GET", "/api/ads").json()["campaigns"]}

    assert now()["Spring caps"]["status"] == "PAUSED"
    assert world.call("POST", "/api/ads/objects/%s/status" % ad_account["campaign"], json={"status": "ACTIVE", "confirm": True}).status_code == 200
    assert now()["Spring caps"]["status"] == "ACTIVE"
    assert world.call("POST", "/api/ads/objects/%s/status" % ad_account["campaign"], json={"status": "PAUSED", "confirm": True}).status_code == 200
    assert now()["Spring caps"]["status"] == "PAUSED"
    assert world.call("POST", "/api/ads/campaigns", json={"name": "Summer caps", "objective": "OUTCOME_SALES", "spend_cap": 100000, "confirm": True}).status_code == 200
    assert now()["Summer caps"]["status"] == "PAUSED" and now()["Summer caps"]["spend_cap"] == "100000"


# ---------------------------------------------------------------------------------------------- disputes
def desk(world) -> dict:
    return world.call("GET", "/api/disputes").json()


def read_store(world) -> dict:
    answer = world.call("POST", "/api/disputes/refresh", key="operator", json={"connection_id": world.store})
    assert answer.status_code == 200, answer.text
    return answer.json()


def facts(world, dispute_id: str, **typed) -> httpx.Response:
    return world.call("POST", "/api/disputes/facts", key="operator", json={"connection_id": world.store, "dispute_id": dispute_id, "facts": typed})


@pytest.fixture(scope="module")
def disputed(world, connected):
    customer = world.shopify.add_customer()
    orders = [world.shopify.add_order(customer, total="80.00") for _ in range(3)]
    due = (datetime.now(timezone.utc) + timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    world.shopify.add_dispute(orders[0], amount="80.00", reason="PRODUCT_NOT_RECEIVED", evidence_due_by=due)
    world.shopify.add_dispute(orders[1], amount="50.00", status="UNDER_REVIEW", evidence_due_by=due)
    world.shopify.add_dispute(orders[2], amount="25.00", status="WON", finalized="2026-12-01", evidence_due_by=None)
    assert read_store(world)["read"] == 3
    return {"orders": orders, "due": due}


def test_disputes_name_the_order_and_every_one_counted_is_listed(world, disputed):
    assert follow(world, disputed["orders"][0]["name"].lstrip("#"), "RR121212121CN").json()["status"] == "tracking"
    seen = desk(world)
    assert "tracking" in seen["queue"][0]["have"]
    (item,) = seen["queue"]
    assert item["order_name"] == disputed["orders"][0]["name"] and item["evidence_due_by"] == disputed["due"], item
    assert [(o["status"], o["amount"], o["order_name"]) for o in seen["others"]] == [
        ("UNDER_REVIEW", 5000, disputed["orders"][1]["name"]), ("WON", 2500, disputed["orders"][2]["name"])], seen["others"]
    assert seen["stats"]["total"] == len(seen["queue"]) + len(seen["others"])


def test_a_date_and_a_link_are_checked_and_a_fact_can_be_changed_and_removed(world, disputed):
    dispute_id = desk(world)["queue"][0]["dispute_id"]
    for typed, message in (
        ({"ordered_at": "last tuesday"}, "Order date: write a date, like 2026-12-24."),
        ({"delivered_at": "2999-01-01"}, "Delivery date: that day has not come yet."),
        ({"policy_url": "not a link"}, "Policy link: write a web address that starts with https://."),
        ({"refunded_total": 12.5}, "Refunded: write an amount of money, not a fraction of a cent."),
        ({"refunded_total": "abc"}, "Refunded: write an amount of money, not a fraction of a cent."),
        ({"customer_messages": "two"}, "Number of messages with the customer: write a whole number."),
    ):
        answer = facts(world, dispute_id, **typed)
        assert answer.status_code == 422 and answer.json()["detail"] == message, (typed, answer.text)
    assert facts(world, dispute_id, ordered_at="2026-12-01", policy_url="https://shop.example/refunds", refunded_total=1250).status_code == 200
    item = desk(world)["queue"][0]
    assert item["typed"] == {"ordered_at": "2026-12-01", "policy_url": "https://shop.example/refunds", "refunded_total": 1250}, item
    assert facts(world, dispute_id, ordered_at="2026-12-02", policy_url="").status_code == 200
    item = desk(world)["queue"][0]
    assert item["typed"] == {"ordered_at": "2026-12-02", "refunded_total": 1250} and "policy_url" in item["missing"], item
    # a value kept before the check was made does not count as held
    put(world, "update shopify_dispute set facts = facts || %s::jsonb where dispute_id = %s", json.dumps({"ordered_at": "last tuesday"}), dispute_id)
    item = desk(world)["queue"][0]
    assert "order_confirmation" in item["missing"] and item["typed"]["ordered_at"] == "last tuesday", item


def test_typed_dates_and_counts_are_noted_and_only_the_carrier_s_report_is_proof_of_delivery(world, disputed):
    dispute_id = desk(world)["queue"][0]["dispute_id"]
    typed = {"ordered_at": "2026-12-01", "delivered_at": "2026-12-08", "customer_messages": 1}
    assert facts(world, dispute_id, **typed).status_code == 200
    item = desk(world)["queue"][0]
    documents = {"order_confirmation", "delivery_proof", "customer_messages"}
    assert documents <= set(item["missing"]) and documents <= set(item["noted"]) and not documents & set(item["have"]), item
    put(world, "update shipment set delivered_at = now() where tracking_number = %s", "RR121212121CN")
    item = desk(world)["queue"][0]
    assert "delivery_proof" in item["have"] and "delivery_proof" not in item["noted"], item
    assert item["facts"]["delivery_reported"] and item["facts"]["delivered_at"] == "2026-12-08", item
    put(world, "update shipment set delivered_at = null where tracking_number = %s", "RR121212121CN")
    assert facts(world, dispute_id, ordered_at="", delivered_at="", customer_messages="").status_code == 200


def test_a_store_that_refuses_is_said_in_words(world, disputed, monkeypatch):
    monkeypatch.setattr(world.shopify, "token", "revoked")
    assert read_store(world)["problem"] == "Shopify refused the store's token. Replace it on the Access page."
    assert desk(world)["stores"][0]["problem"] == "Shopify refused the store's token. Replace it on the Access page."
    monkeypatch.undo()
    from app.connectors.fake_http import Fault

    world.shopify.faults.extend([Fault(503, {"errors": "down"})] * 8)
    down = read_store(world)["problem"]
    world.shopify.faults.clear()
    assert down == "Shopify could not be reached. It will be tried again.", down
    assert read_store(world)["problem"] is None


def test_the_form_and_the_server_call_each_typed_fact_by_one_name_and_a_count_says_it_is_a_number():
    """A box labelled "Messages with the customer" was taken for the messages themselves, then refused for not being a whole number."""
    import re
    from pathlib import Path

    from app.automations import disputes

    form = (Path(__file__).resolve().parents[1] / "web" / "components" / "operations" / "DisputesSection.tsx").read_text(encoding="utf-8")
    typed = re.findall(r'\["(\w+)", "([^"]+)", "(\w+)"\]', form[form.index("const TYPED = ["):form.index("] as const;")])
    assert {key for key, _, _ in typed} == set(disputes.TYPED_FACTS)
    assert {key: label for key, label, _ in typed} == disputes.LABELS
    counts = [label for _, label, kind in typed if kind == "count"]
    assert counts and all(label.startswith("Number of ") for label in counts), counts


def test_two_stores_with_the_same_order_number_never_send_one_customer_the_others_parcel(world, connected):
    north, south = "north5001@example.test", "south5001@example.test"
    # the ids Shopify gives are its own for each store; the number "#5001" is not
    fulfillment(world, 911, "#5001.1", 71001, "RR501111111CN", north)
    fulfillment(world, 912, "#5001.2", 71001, "RR501222222CN", north)
    fulfillment(world, 913, "#5001.1", 81001, "RR501333333CN", south)
    fulfillment(world, 914, "#5001.2", 81001, "RR501444444CN", south)
    world.until(lambda: len(told(world, north)) + len(told(world, south)) == 4)
    assert sorted(told(world, north)) == ["RR501111111CN", "RR501222222CN"] and sorted(told(world, south)) == ["RR501333333CN", "RR501444444CN"]
    held = world.rows("select shop_order_id, tracking_number, email from shipment where shop_order_id in ('71001', '81001') order by tracking_number")
    assert held == [("71001", "RR501111111CN", north), ("71001", "RR501222222CN", north), ("81001", "RR501333333CN", south), ("81001", "RR501444444CN", south)]
    # the same delivery of the second store again finds its own row, and makes no fifth one
    fulfillment(world, 914, "#5001.2", 81001, "RR501444444CN", south, "fulfillments/update")
    assert world.rows("select count(*) from shipment where shop_order_id in ('71001', '81001')") == [(4,)]


def test_a_typed_order_is_not_taken_over_by_another_stores_parcel_of_the_same_number(world, connected):
    south, north = "south5201@example.test", "north5201@example.test"
    assert follow(world, "5201", "RR520111111CN", email=south).json()["status"] == "tracking"
    assert follow(world, "5202", "RR520333333CN").json()["status"] == "tracking"
    second = world.rows("insert into platform_connection select (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'external_account', "
                        "'second.myshopify.com'))).* from platform_connection c where c.id = %s returning id", world.store)[0][0]
    try:
        # the first store fulfils its own #5201: another parcel, another buyer
        fulfillment(world, 931, "#5201.1", 73001, "RR520222222CN", north)
        world.until(lambda: told(world, north) == ["RR520222222CN"])
        assert told(world, south) == ["RR520111111CN"] and rows(world)["5201"]["tracking_number"] == "RR520111111CN"
        # the number a person typed is proof enough that it is the same parcel
        fulfillment(world, 932, "#5202.1", 73002, "RR520333333CN", north)
        assert world.rows("select order_id from shipment where tracking_number = 'RR520333333CN'") == [("5202",)]
    finally:
        world.rows("delete from platform_connection where id = %s", second)


def test_an_address_erased_while_a_carrier_update_is_handled_is_not_written_back(world, connected, monkeypatch):
    email, number = "midpush@example.test", "RR530111111CN"
    assert follow(world, "5301", number, email=email).json()["status"] == "tracking"
    answered, removed = world.klaviyo._handle, []

    def removes_first(seen):
        if not removed and email.encode() in seen.body:
            removed.append(world.call("POST", "/api/shipments/remove", key="operator", json={"order_id": "5301"}).status_code)
        return answered(seen)

    monkeypatch.setattr(world.klaviyo, "_handle", removes_first)
    world.track17.set_status(number, "Delivered", "Delivered_Other")
    assert world.track17.push(number) == 200
    assert removed == [200]
    assert world.rows("select email, state::text like %s, state ->> 'erased' from shipment where order_id = '5301'", "%midpush@%") == [(None, False, "true")]


def test_shopifys_requests_to_erase_take_the_address_off_the_orders(world, connected):
    email, other = "erase@example.test", "keep@example.test"
    fulfillment(world, 921, "#5101.1", 72001, "RR510111111CN", email)
    fulfillment(world, 922, "#5102.1", 72002, "RR510222222CN", other)
    world.until(lambda: len(told(world, email)) == 1 and len(told(world, other)) == 1)
    assert shopify_delivery(world, "customers/redact", {"customer": {"email": email}, "orders_to_redact": [72001]}, "w-%s" % uuid.uuid4().hex).status_code == 200
    emails = lambda: dict(world.rows("select shop_order_id, email from shipment where shop_order_id in ('72001', '72002')"))  # noqa: E731
    assert emails() == {"72001": None, "72002": other}
    assert world.rows("select count(*) from shipment where shop_order_id = '72001' and state::text like %s", "%erase@%") == [(0,)]
    # two days after an uninstall the store is no longer connected, and the request must still be acted on
    world.rows("update platform_connection set status = 'revoked' where id = %s", world.store)
    try:
        assert shopify_delivery(world, "shop/redact", {"shop_domain": "x"}, "w-%s" % uuid.uuid4().hex).status_code == 200
        assert emails() == {"72001": None, "72002": None}
    finally:
        world.rows("update platform_connection set status = 'active' where id = %s", world.store)


def test_a_store_removed_with_its_figures_can_still_be_asked_to_erase_a_customer(world, connected):
    email = "gone@example.test"
    assert follow(world, "5401", "RR540111111CN", email=email).json()["status"] == "tracking"
    store = world.rows("insert into platform_connection select (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'external_account', "
                       "'gone.myshopify.com'))).* from platform_connection c where c.id = %s returning id", world.store)[0][0]
    removed = world.call("POST", "/api/access/connections/%s/disconnect?remove_figures=true" % store)
    assert removed.status_code == 200 and removed.json()["figures_kept"] is False, removed.text
    raw = json.dumps({"customer": {"email": email}, "orders_to_redact": []}).encode()
    signature = base64.b64encode(hmac.new(SHOPIFY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    answer = httpx.post(world.base + "/api/webhooks/shopify", content=raw, timeout=30,
                        headers={"X-Shopify-Topic": "customers/redact", "X-Shopify-Shop-Domain": "gone.myshopify.com", "X-Shopify-Webhook-Id": "w-%s" % uuid.uuid4().hex,
                                 "X-Shopify-Hmac-Sha256": signature, "Content-Type": "application/json"})
    assert answer.status_code == 200 and answer.json() == {"result": "received"}, answer.text
    assert world.rows("select email from shipment where order_id = '5401'") == [(None,)]


def test_the_address_a_person_typed_on_a_dispute_goes_with_the_customers_erase_request(world, connected):
    world.rows("insert into shopify_dispute (connection_id, dispute_id, tenant_id, order_id, facts) values (%s, 'd-erase', %s, 'gid://shopify/Order/54021', %s::jsonb)",
               world.store, world.tenant, json.dumps({"customer_ip": "203.0.113.7", "product": "a lamp"}))
    assert shopify_delivery(world, "customers/redact", {"customer": {}, "orders_to_redact": [54021]}, "w-%s" % uuid.uuid4().hex).status_code == 200
    assert world.rows("select facts::text from shopify_dispute where dispute_id = 'd-erase'") == [('{"product": "a lamp"}',)]
