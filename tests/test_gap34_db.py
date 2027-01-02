"""The gaps the thirty-fourth review round found: a record a person deleted or changed in an outside tool, a correction a retry lost, work a restart dropped.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback. A turn of the
clock is a row dated back and a tick.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import uuid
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

from app.api.auth import hash_key  # noqa: E402
from app.connectors import textract_fake  # noqa: E402
from automations_world import SHOP, SHOPIFY_WEBHOOK_SECRET, World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS, shopify_delivery  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap34") / "app.log")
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


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


def follow(world, order_id: str, number: str, **more) -> dict:
    answer = world.call("POST", "/api/shipments", key="operator", json={"order_id": order_id, "tracking_number": number, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


def row(world, order_id: str) -> dict:
    return next(s for s in world.call("GET", "/api/shipments").json()["shipments"] if s["order_id"] == order_id)


def retried(world, order_id: str, until: str = "tracking") -> dict:
    put(world, "update shipment set updated_at = now() - interval '2 hours' where order_id = %s", order_id)
    world.tick()
    world.until(lambda: row(world, order_id)["status"] == until)
    return row(world, order_id)


def quiet(world, order_id: str, age: str = "1 day") -> None:
    """A parcel with no news for seven hours, followed `age` ago, and a turn of the clock that is waited for."""
    put(world, "update shipment set updated_at = now() - interval '7 hours', asked_at = null, created_at = now() - %s::interval where order_id = %s", age, order_id)
    world.tick()


def delete_task(world, task_id: str) -> None:
    """A person deletes the task in ClickUp."""
    held = world.clickup.tasks.pop(task_id)
    world.clickup.lists[held["list"]["id"]].remove(task_id)


def events(world, metric: str, number: str) -> list[dict]:
    return [e for e in world.klaviyo.events if metric in str(e) and number in str(e)]


def news(world, number: str, status: str, sub: str | None = None) -> int:
    world.track17.set_status(number, status, sub or status + "_Other")
    return world.track17.push(number)


def comments(world, task_id: str) -> str:
    return " | ".join(c["text"] for c in world.clickup.comments.get(task_id, []))


def answering(status: int, body: dict | None = None):
    return lambda seen: (status, {}, body or {"errors": [{"detail": "the stand-in says %d" % status}]}, False)


# ---------------------------------------------------------------------------------------------- F1: a task a person deleted in ClickUp
def test_a_parcel_whose_task_was_deleted_is_still_delivered(world, connected):
    number = "RR340000001CN"
    follow(world, "3401", number, email="one@example.test")
    task = row(world, "3401")["task_id"]
    delete_task(world, task)
    assert news(world, number, "Delivered") == 200
    held = row(world, "3401")
    assert held["status"] == "delivered" and held["delivered_at"] and held["note"] is None and held["task_id"] is None, held
    assert events(world, "Order Delivered", number)


def test_a_problem_on_a_parcel_whose_task_was_deleted_opens_a_new_task(world, connected):
    number = "RR340000002CN"
    follow(world, "3402", number, email="two@example.test")
    task = row(world, "3402")["task_id"]
    # ClickUp's webhook told the hub, so the row holds "deleted" beside the old task
    put(world, "update shipment set task_status = 'deleted' where order_id = '3402'")
    delete_task(world, task)
    assert news(world, number, "DeliveryFailure") == 200
    held = row(world, "3402")
    assert held["status"] == "problem" and held["task_id"] and held["task_id"] != task and held["task_status"] is None, held
    assert world.clickup.tasks[held["task_id"]]["priority"] == 1 and "DeliveryFailure" in comments(world, held["task_id"])


def test_a_corrected_number_gets_a_new_task_when_the_old_one_was_deleted(world, connected):
    follow(world, "3403", "RR340000003CN", email="three@example.test")
    task = row(world, "3403")["task_id"]
    delete_task(world, task)
    assert follow(world, "3403", "RR340000004CN", was="RR340000003CN")["status"] == "tracking"
    held = row(world, "3403")
    assert held["task_id"] and held["task_id"] != task and held["note"] is None, held
    assert "RR340000004CN" in world.clickup.tasks[held["task_id"]]["name"]


def test_following_an_order_again_replaces_its_deleted_task(world, connected):
    follow(world, "3404", "RR340000005CN")
    task = row(world, "3404")["task_id"]
    delete_task(world, task)
    assert world.call("POST", "/api/shipments/remove", key="operator", json={"order_id": "3404"}).status_code == 200
    assert follow(world, "3404", "RR340000005CN")["status"] == "tracking"
    assert row(world, "3404")["task_id"] not in (None, task)


def test_a_parcel_too_old_to_ask_about_no_longer_says_it_will_be_tried_again(world, connected, monkeypatch):
    number = "RR340000006CN"
    follow(world, "3405", number, email="five@example.test")
    monkeypatch.setattr(world.clickup, "_comment", lambda tid, body: world.clickup._error(500, "down", "ECODE_1"))
    assert news(world, number, "Delivered") == 500
    monkeypatch.undo()
    assert "will be tried again" in row(world, "3405")["note"]
    quiet(world, "3405", "91 days")
    world.until(lambda: "will be tried again" not in (row(world, "3405")["note"] or ""))
    assert row(world, "3405")["note"].startswith("A tracking status could not be handled") and "90 days" in row(world, "3405")["note"]


def test_a_task_moved_to_another_list_is_closed_with_that_lists_status(world, connected):
    number = "RR340000007CN"
    follow(world, "3406", number)
    task = row(world, "3406")["task_id"]
    world.clickup.add_list("902")
    world.clickup.statuses["902"] = [("open", "open"), ("shipped", "closed")]
    world.clickup.lists["901"].remove(task)
    world.clickup.lists["902"].append(task)
    world.clickup.tasks[task]["list"] = {"id": "902"}
    assert news(world, number, "Delivered") == 200
    assert row(world, "3406")["status"] == "delivered" and world.clickup.tasks[task]["status"]["status"] == "shipped"


# ---------------------------------------------------------------------------------------------- F2: a correction made while a service was down
@pytest.mark.parametrize("vendor, order, old, new", [("klaviyo", "3411", "RR340000011CN", "RR340000012CN"), ("clickup", "3412", "RR340000013CN", "RR340000014CN")])
def test_a_number_corrected_during_an_outage_still_reaches_the_task(world, connected, monkeypatch, vendor, order, old, new):
    follow(world, order, old, email=order + "@example.test")
    task = row(world, order)["task_id"]
    monkeypatch.setattr(getattr(world, vendor), "_handle", answering(500))
    assert follow(world, order, new, was=old)["status"] == "pending"
    monkeypatch.undo()
    held = retried(world, order)
    assert held["task_id"] == task and new in world.clickup.tasks[task]["name"], (held, world.clickup.tasks[task]["name"])
    assert "Tracking number corrected to %s." % new in comments(world, task)


def test_a_comment_that_failed_after_the_rename_is_added_by_the_retry(world, connected, monkeypatch):
    follow(world, "3413", "RR340000015CN")
    task = row(world, "3413")["task_id"]
    monkeypatch.setattr(world.clickup, "_comment", lambda tid, body: world.clickup._error(500, "down", "ECODE_1"))
    assert follow(world, "3413", "RR340000016CN", was="RR340000015CN")["status"] == "pending"
    monkeypatch.undo()
    retried(world, "3413")
    assert "Tracking number corrected to RR340000016CN." in comments(world, task)


def test_a_corrected_carrier_code_is_sent_to_17track(world, connected):
    follow(world, "3414", "RR340000017CN")
    task = row(world, "3414")["task_id"]
    assert world.track17.registered["RR340000017CN"]["carrier"] == 3011
    assert follow(world, "3414", "RR340000017CN", was="RR340000017CN", carrier=21051)["status"] == "tracking"
    assert world.track17.registered["RR340000017CN"]["carrier"] == 21051
    assert "Carrier code set to 21051." in comments(world, task)


def test_a_carrier_change_17track_cannot_make_yet_is_tried_again_and_one_it_refuses_is_said(world, connected):
    follow(world, "3415", "RR340000018CN")
    world.track17.change_refusal = (-18019808, "The tracking result has not been returned yet.")
    assert follow(world, "3415", "RR340000018CN", was="RR340000018CN", carrier=21051)["status"] == "pending"
    world.track17.change_refusal = None
    retried(world, "3415")
    assert world.track17.registered["RR340000018CN"]["carrier"] == 21051

    world.track17.change_refusal = (-18019807, "The times for changing carrier exceed limit.")
    answer = follow(world, "3415", "RR340000018CN", was="RR340000018CN", carrier=100002)
    world.track17.change_refusal = None
    assert answer["status"] == "tracking" and "kept the old carrier code" in answer["note"] and "exceed limit" in answer["note"], answer
    assert "Carrier code set to 100002." not in comments(world, row(world, "3415")["task_id"])


def test_a_number_corrected_after_delivery_is_told_delivered_again_on_a_reopened_task(world, connected):
    follow(world, "3416", "RR340000019CN", email="again@example.test")
    task = row(world, "3416")["task_id"]
    assert news(world, "RR340000019CN", "Delivered") == 200
    assert world.clickup.tasks[task]["status"]["status"] == "complete"
    follow(world, "3416", "RR340000020CN", was="RR340000019CN")
    assert world.clickup.tasks[task]["status"]["status"] == "to do", "the new parcel is on its way"
    assert news(world, "RR340000020CN", "Delivered") == 200
    assert events(world, "Order Delivered", "RR340000020CN"), world.klaviyo.events[-3:]
    assert world.clickup.tasks[task]["status"]["status"] == "complete"


def test_an_email_corrected_after_delivery_gets_the_delivery_too(world, connected):
    number = "RR340000021CN"
    follow(world, "3417", number, email="wrong@example.test")
    assert news(world, number, "Delivered") == 200
    follow(world, "3417", number, was=number, email="right@example.test")
    assert row(world, "3417")["status"] == "delivered"
    told = events(world, "Order Delivered", number)
    assert len(told) == 2, told


# ---------------------------------------------------------------------------------------------- a record changed or removed elsewhere
def test_a_number_deleted_in_17track_is_said_and_can_be_registered_again(world, connected):
    number = "RR340000022CN"
    follow(world, "3421", number)
    del world.track17.registered[number]
    quiet(world, "3421")
    world.until(lambda: row(world, "3421")["status"] == "failed")
    assert "17TRACK no longer holds this number" in row(world, "3421")["note"], row(world, "3421")
    assert follow(world, "3421", number, was=number)["status"] == "tracking"
    assert number in world.track17.registered


def test_a_fulfillment_cancelled_in_shopify_is_no_longer_followed(world, connected):
    fulfillment = {"id": 88001, "order_id": 8800, "name": "#8800.1", "status": "success", "tracking_number": "RR340000023CN", "created_at": "2026-12-20T10:00:00Z",
                   "updated_at": "2026-12-20T10:00:00Z"}
    held = lambda: {s["order_id"]: s for s in world.call("GET", "/api/shipments").json()["shipments"]}
    assert shopify_delivery(world, "fulfillments/create", fulfillment, "r34-c1").status_code == 200
    world.until(lambda: held().get("#8800", {}).get("task_id"))
    assert shopify_delivery(world, "fulfillments/update", {**fulfillment, "status": "cancelled", "updated_at": "2026-12-20T11:00:00Z"}, "r34-c2").status_code == 200
    gone = held()["#8800"]
    assert gone["status"] == "stopped" and "cancelled" in gone["note"], gone
    again = {**fulfillment, "id": 88002, "name": "#8800.2", "tracking_number": "RR340000024CN", "updated_at": "2026-12-20T12:00:00Z"}
    assert shopify_delivery(world, "fulfillments/create", again, "r34-c3").status_code == 200
    world.until(lambda: held().get("#8800.2", {}).get("task_id"))
    assert held()["#8800"]["status"] == "stopped" and held()["#8800.2"]["status"] == "tracking"


def test_a_filed_receipt_moved_before_its_link_was_made_stops_being_retried(world, connected, monkeypatch):
    image = good_image(world, "r34-moved.png")
    monkeypatch.setattr(world.dropbox, "_create_link", lambda arg: (500, {}, {"error_summary": "down"}))
    held = upload(world, "r34-moved.png", image).json()
    monkeypatch.undo()
    assert held["filed_path"] and "link" in held["filing_problem"], held
    world.dropbox.remove(held["filed_path"])
    turn(world)
    back = receipt(world, "r34-moved.png")
    assert "moved or deleted in Dropbox" in back["filing_problem"] and "tried again" not in back["filing_problem"], back
    assert put(world, "select count(*) from receipt_unfiled where receipt_id = %s::uuid", back["id"]) == [(0,)]


# ---------------------------------------------------------------------------------------------- F3: a restart while a receipt is being filed
def good_image(world, name: str) -> bytes:
    image = b"\x89PNG-" + name.encode()
    world.textract.load(image, [textract_fake.field("SUBTOTAL", "4.00"), textract_fake.field("TOTAL", "4.00")])
    return image


def upload(world, name: str, data: bytes) -> httpx.Response:
    return world.call("POST", "/api/receipts", key="operator", json={"name": name, "content_base64": base64.b64encode(data).decode()})


def receipt(world, name: str) -> dict:
    return next(r for r in world.call("GET", "/api/receipts").json()["receipts"] if r["name"] == name)


def turn(world) -> None:
    put(world, "update receipt_unfiled set next_try_at = now()")
    world.tick()
    world.until(lambda: not put(world, "select 1 from receipt_unfiled where next_try_at <= now()") and not put(world, "select 1 from receipt where reading_until is not null"))


@pytest.mark.parametrize("landed", [False, True])
def test_a_receipt_whose_filing_a_restart_cut_off_is_said_and_filed(world, connected, monkeypatch, landed):
    name = "r34-restart-%d.png" % landed
    image = good_image(world, name)
    answer, entered, release = world.dropbox._handle, threading.Event(), threading.Event()

    def stalled(seen):
        if not seen.path.endswith("/files/upload"):
            return answer(seen)
        if landed:
            answer(seen)
        entered.set()
        release.wait(60)
        return 0, {}, b"", True

    monkeypatch.setattr(world.dropbox, "_handle", stalled)

    def send() -> None:
        try:
            upload(world, name, image)
        except httpx.HTTPError:
            pass  # the server was stopped under it

    sender = threading.Thread(target=send)
    sender.start()
    assert entered.wait(30)
    world.restart()
    release.set()
    sender.join(30)
    monkeypatch.undo()
    held = receipt(world, name)
    assert held["filed_path"] is None and held["filing_problem"], held
    put(world, "update receipt set reading_until = now() - interval '1 second' where reading_until is not null")
    turn(world)
    done = receipt(world, name)
    assert done["filed_path"] and done["filing_problem"] is None, done
    assert len([p for p in world.dropbox.files if "r34-restart-%d" % landed in p]) == 1


# ---------------------------------------------------------------------------------------------- F4: a malformed value is refused, never a 500
def test_a_malformed_connection_id_is_refused(world):
    assert world.call("GET", "/api/kpis?connection_id=abc").status_code == 422
    answer = world.call("POST", "/api/sync", json={"connection_id": "abc", "days": 7})
    assert answer.status_code == 404, answer.text


def test_half_of_a_character_pair_in_any_body_is_refused_in_words_and_never_answers_500(world):
    """A lone surrogate (half an emoji, as a cut-off paste leaves it) cannot be stored or sent back. Every route that takes a body, so one added later is covered too."""
    from app.api.main import app

    body = json.dumps({"label": "a\ud800b", "anything": [{"deep": "\udfff"}]})
    tried = []
    for path, methods in app.openapi()["paths"].items():
        for method in set(methods) & {"post", "put", "patch"}:
            url = re.sub(r"\{\w+\}", str(uuid.uuid4()), path)
            answer = world.call(method.upper(), url, content=body, headers={"Content-Type": "application/json"})
            tried.append(path)
            if path == "/api/events":    # the collector checks its own body, event by event, so a shop page can read the answer (test_events_api_db.py)
                assert answer.status_code == 400 and "write_key" in answer.text, (path, answer.status_code, answer.text)
                continue
            assert answer.status_code == 422 and "cannot be saved" in answer.text, (path, answer.status_code, answer.text)
    assert len(tried) > 30, tried


def test_half_a_pair_written_as_raw_bytes_is_refused_and_a_whole_one_is_kept(world):
    raw = world.call("POST", "/api/access/keys", content=b'{"label": "a\xed\xa0\x80", "role": "viewer"}', headers={"Content-Type": "application/json"})
    assert raw.status_code == 422 and "cannot be saved" in raw.text, (raw.status_code, raw.text)
    for label, sent in (("face \U0001f600", '"face \\ud83d\\ude00"'), ("\ud55c\uae00", '"\ud55c\uae00"')):    # an escaped pair, and Korean, whose bytes also begin with ED
        answer = world.call("POST", "/api/access/keys", content=('{"label": %s, "role": "viewer"}' % sent).encode("utf-8"), headers={"Content-Type": "application/json"})
        assert answer.status_code == 201 and answer.json()["label"] == label, (answer.status_code, answer.text)


@pytest.mark.parametrize("method,url,body,refusal", [
    ("GET", "/api/jobs/review?run_id=abc", None, 422),
    ("POST", "/api/jobs/runs/abc/manual", {"reason": "by hand"}, 404),
    ("POST", "/api/jobs/review/abc/answer", {"answer": "yes"}, 409),
    ("POST", "/api/jobs/apply", {"apply_url": "https://jobs.example.test/1", "job_id": "abc"}, 422),
    ("POST", "/api/jobs/apply", {"apply_url": "https://jobs.example.test/1", "job_id": "00000000-0000-0000-0000-000000000000"}, 404),
])
def test_a_malformed_or_unknown_job_id_is_refused(world, method, url, body, refusal):
    answer = world.call(method, url, **({"json": body} if body else {}))
    assert answer.status_code == refusal, (answer.status_code, answer.text)


@pytest.mark.parametrize("path,body", [
    ("/api/portal/orders", {"clinic_id": "abc"}),
    ("/api/portal/invoices", {"clinic_id": "abc", "lines": [{"description": "x", "quantity": 1, "unit_amount_minor": 100}]}),
])
def test_a_clinic_id_that_is_not_an_id_is_refused_in_the_portal(world, path, body):
    token = "r34-portal-%s" % uuid.uuid4()
    user = put(world, "insert into portal_user (tenant_id, role, label) values (%s, 'admin', 'gap34') returning id", world.tenant)[0][0]
    put(world, "insert into portal_credential (tenant_id, user_id, key_hash) values (%s, %s, %s)", world.tenant, user, hash_key(token))
    answer = httpx.post(world.base + path, json=body, headers={"Authorization": "Bearer " + token, "Idempotency-Key": str(uuid.uuid4())}, timeout=30, trust_env=False)
    assert answer.status_code == 422, (answer.status_code, answer.text)


@pytest.mark.parametrize("error", ["CheckViolationError", "NumericValueOutOfRangeError", "InvalidTextRepresentationError"])
def test_a_value_the_database_turns_down_in_the_portal_is_said_and_not_a_500(error):
    """A currency of one letter or an amount past what a column holds reaches the database, which answers with one of these."""
    import asyncpg
    from app.api.portal import refuse

    assert refuse(getattr(asyncpg.exceptions, error)("turned down")).status_code == 422


@pytest.mark.parametrize("month", ["9999-12", "0000-01", "0001-01"])
def test_a_month_at_the_ends_of_the_calendar_is_refused_and_not_a_500(world, month):
    for method, end in (("get", "deck"), ("get", "download"), ("get", "stores"), ("post", "delivered")):
        answer = world.call(method.upper(), "/api/reports/monthly/%s/%s" % (month, end))
        assert 400 <= answer.status_code < 500, (end, answer.status_code, answer.text)


@pytest.fixture
def cut_off(world, monkeypatch):
    """The webhook on the app in this process, with everything it leaves for after its answer thrown away, as a server stopped right there throws it away."""
    import asyncio
    from contextlib import AsyncExitStack

    from fastapi import BackgroundTasks

    from app.api.main import app

    for name, value in world.environment().items():
        if os.environ.get(name) != value:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, *args, **kwargs: None)
    loop, client, stack = asyncio.new_event_loop(), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test"), AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(app.router.lifespan_context(app)))

    def deliver(topic: str, body: dict, webhook_id: str):
        raw = json.dumps(body).encode()
        seal = base64.b64encode(hmac.new(SHOPIFY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256).digest()).decode()
        headers = {"X-Shopify-Topic": topic, "X-Shopify-Shop-Domain": SHOP, "X-Shopify-Webhook-Id": webhook_id, "X-Shopify-Hmac-Sha256": seal, "Content-Type": "application/json"}
        return loop.run_until_complete(client.post("/api/webhooks/shopify", content=raw, headers=headers))

    yield deliver
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(client.aclose())
    loop.close()


def test_a_fulfillment_is_written_down_before_its_delivery_is_recorded(world, connected, cut_off):
    fulfillment = {"id": 7301, "order_id": 7300, "status": "success", "tracking_number": "RR734000001CN", "email": "buyer@example.test",
                   "line_items": [{"title": "Mug"}], "created_at": "2026-12-20T10:00:00Z"}
    assert cut_off("fulfillments/create", fulfillment, "r34-cut-ful").status_code == 200
    assert "7300" in {s["order_id"] for s in world.call("GET", "/api/shipments").json()["shipments"]}


def test_a_paid_order_is_held_for_the_clock_before_the_delivery_is_answered(world, cut_off, monkeypatch):
    from app.conversions import meta

    monkeypatch.setattr(meta, "ready", lambda: None)
    order = {"id": 7400, "email": "buyer@example.test", "total_price": "12.00", "currency": "USD", "processed_at": "2026-12-30T21:00:00Z"}
    assert cut_off("orders/paid", order, "r34-cut-paid").status_code == 200
    assert world.rows("select conversion_event is not null from shopify_delivery where webhook_id = 'r34-cut-paid'") == [(True,)]


def test_an_uninstalled_shop_is_cleaned_up_before_the_delivery_is_answered(world, cut_off, monkeypatch):
    from app.api import shopify_webhook

    cleaned = []

    async def record(db, stores):
        cleaned.extend(stores)

    monkeypatch.setattr(shopify_webhook, "_gone", record)
    assert cut_off("app/uninstalled", {"id": 1}, "r34-cut-gone").status_code == 200
    assert [store for _tenant, store in cleaned] == [world.store]


@pytest.mark.parametrize("value", [True, -1, 1e308, 10 ** 19])
def test_a_number_where_an_order_carries_a_list_is_read_as_no_list(value):
    from app.automations import shipping
    from app.conversions import sale

    assert sale.attributes({"line_items": value, "note_attributes": value}) == {}
    assert sale.attributes({"line_items": [{"properties": value}]}) == {}
    assert shipping.from_fulfillment({"order_id": 1, "tracking_number": "RR1CN", "line_items": value})["items"] == []


def test_each_tracking_number_of_a_fulfillment_is_a_parcel_of_its_own():
    from app.automations import shipping

    body = {"id": 77, "order_id": 9, "name": "#1001.1", "tracking_number": "RR1CN", "tracking_numbers": ["RR1CN", "RR2CN", "RR2CN"], "line_items": []}
    assert [(p["order_id"], p["tracking_number"], p["shop_fulfillment_id"]) for p in shipping.boxes(body)] == [("#1001", "RR1CN", "77"), ("#1001 box 2", "RR2CN", "77:2")]
    assert shipping.boxes({**body, "tracking_numbers": "RR2CN"}) == [shipping.from_fulfillment(body)]
    assert shipping.boxes({**body, "tracking_number": None, "tracking_numbers": []}) == []
