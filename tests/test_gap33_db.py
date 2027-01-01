"""The gaps the thirty-third review round found: work given up during an outage, an access fault read as a bad file, and notes that outlive what they are about.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback. A turn of the
clock is a row dated back and a tick.
"""
from __future__ import annotations

import base64
import os
import sys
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
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap33") / "app.log")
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


def follow(world, order_id: str, number: str, **more) -> httpx.Response:
    return world.call("POST", "/api/shipments", key="operator", json={"order_id": order_id, "tracking_number": number, **more})


def row(world, order_id: str) -> dict:
    return next(s for s in world.call("GET", "/api/shipments").json()["shipments"] if s["order_id"] == order_id)


def tool(world, name: str) -> dict:
    return next(t["connected"] for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == name)


def answering(status: int, body: dict | None = None):
    """What a stand-in's `_handle` gives for a vendor that answers every request this way."""
    return lambda seen: (status, {}, body or {"errors": [{"detail": "the stand-in says %d" % status}]}, False)


# ---------------------------------------------------------------------------------------------- a shipment during a vendor's outage
def attempts(world, order_id: str) -> int:
    return put(world, "select attempts from shipment where order_id = %s", order_id)[0][0]


def turn(world, order_id: str, ago: str = "2 hours") -> None:
    """One turn of the clock, late enough by default for any wait between tries."""
    before = put(world, "update shipment set updated_at = now() - %s::interval where order_id = %s returning attempts, status", ago, order_id)[0]
    assert before[1] == "pending", before
    world.tick()
    world.until(lambda: put(world, "select 1 from shipment where order_id = %s and lease_until is null and (attempts > %s or status <> 'pending')", order_id, before[0]))


def test_an_outage_longer_than_eight_tries_is_waited_out_and_the_customer_is_told_when_it_ends(world, connected, monkeypatch):
    email, number = "outage@example.test", "1Z999AA13300000001"
    monkeypatch.setattr(world.klaviyo, "_handle", answering(503))
    assert follow(world, "7001", number, email=email).json()["status"] == "pending"
    for _ in range(10):
        turn(world, "7001")
    held = row(world, "7001")
    assert held["status"] == "pending" and held["note"] == "Klaviyo could not be reached. It will be tried again.", held
    # the task does not wait for the customer's message
    assert held["task_id"] and held["customer_told"] is False, held
    monkeypatch.undo()
    put(world, "update shipment set updated_at = now() - interval '2 hours' where order_id = '7001'")
    world.tick()
    world.until(lambda: row(world, "7001")["status"] == "tracking")
    assert row(world, "7001")["customer_told"] is True
    comments = [c for c in world.clickup.comments.get(held["task_id"], [])]
    assert "Customer event sent" in str(comments), comments


def test_the_tries_are_further_apart_the_longer_it_fails(world, connected, monkeypatch):
    monkeypatch.setattr(world.klaviyo, "_handle", answering(503))
    assert follow(world, "7002", "1Z999AA13300000002", email="apart@example.test").json()["status"] == "pending"
    assert follow(world, "7003", "1Z999AA13300000003", email="beside@example.test").json()["status"] == "pending"
    # four tries failed: the fifth waits eight minutes
    put(world, "update shipment set attempts = 4, updated_at = now() - interval '5 minutes' where order_id = '7002'")
    turn(world, "7003", "2 minutes")  # the oldest row goes first, so a turn that reached its neighbour had passed this one over
    assert attempts(world, "7002") == 4
    put(world, "update shipment set updated_at = now() - interval '9 minutes' where order_id = '7002'")
    world.tick()
    world.until(lambda: attempts(world, "7002") == 5)


def test_an_outage_of_days_is_given_up_and_a_refused_key_still_after_eight_tries(world, connected, monkeypatch):
    monkeypatch.setattr(world.klaviyo, "_handle", answering(503))
    assert follow(world, "7004", "1Z999AA13300000004", email="days@example.test").json()["status"] == "pending"
    put(world, "update shipment set attempts = 79 where order_id = '7004'")
    turn(world, "7004")
    held = row(world, "7004")
    assert held["status"] == "failed" and held["note"] == "Klaviyo could not be reached. The hub stopped after 80 tries: press Try again.", held

    monkeypatch.setattr(world.klaviyo, "_handle", answering(401))
    assert follow(world, "7005", "1Z999AA13300000005", email="key@example.test").json()["status"] == "pending"
    put(world, "update shipment set attempts = 7 where order_id = '7005'")
    turn(world, "7005")
    held = row(world, "7005")
    assert held["status"] == "failed" and held["note"].endswith("The hub stopped after 8 tries: press Try again."), held


def test_connecting_the_tool_again_ends_the_long_wait(world, connected, monkeypatch):
    monkeypatch.setattr(world.klaviyo, "_handle", answering(503))
    assert follow(world, "7006", "1Z999AA13300000006", email="again@example.test").json()["status"] == "pending"
    put(world, "update shipment set attempts = 30 where order_id = '7006'")
    monkeypatch.undo()
    assert world.call("POST", "/api/tools/klaviyo", json={"fields": TOOL_FIELDS["klaviyo"]}).status_code == 201
    assert attempts(world, "7006") == 0


# ---------------------------------------------------------------------------------------------- AWS refusing the account, not the file
def upload(world, name: str, data: bytes) -> httpx.Response:
    return world.call("POST", "/api/receipts", key="operator", json={"name": name, "content_base64": base64.b64encode(data).decode()})


def names(world) -> set[str]:
    return {r["name"] for r in world.call("GET", "/api/receipts").json()["receipts"]}


def good_image(world, name: str) -> bytes:
    image = b"\x89PNG-" + name.encode()
    world.textract.load(image, [textract_fake.field("SUBTOTAL", "4.00"), textract_fake.field("TOTAL", "4.00")])
    return image


DENIED = {"__type": "AccessDeniedException", "message": "User is not authorized to perform: textract:AnalyzeExpense"}


@pytest.mark.parametrize("refusal", ["AccessDeniedException", "ExpiredTokenException", "SubscriptionRequiredException"])
def test_a_receipt_uploaded_while_aws_refuses_the_account_is_not_kept_as_unreadable(world, connected, monkeypatch, refusal):
    image = good_image(world, "r33-%s.png" % refusal)
    monkeypatch.setattr(world.textract, "_handle", answering(400, {"__type": refusal, "message": "no"}))
    answer = upload(world, "r33-%s.png" % refusal, image)
    assert answer.status_code == 422 and answer.json()["detail"].startswith("Amazon Textract "), answer.text
    assert "r33-%s.png" % refusal not in names(world)
    monkeypatch.undo()
    again = upload(world, "r33-%s.png" % refusal, image)
    assert again.status_code == 200 and again.json()["readable"] is True and "already_read" not in again.json(), again.text


def test_the_folder_read_while_aws_denies_access_offers_the_same_file_again(world, connected, monkeypatch):
    world.dropbox.put("/receipts/inbox/r33-folder.png", good_image(world, "r33-folder.png"))
    monkeypatch.setattr(world.textract, "_handle", answering(400, DENIED))
    refused = world.call("POST", "/api/receipts/inbox", key="operator")
    assert refused.status_code >= 400, refused.text
    assert "Amazon Textract refused" in tool(world, "dropbox")["problem"], tool(world, "dropbox")
    assert "r33-folder.png" not in names(world)
    monkeypatch.undo()
    assert world.call("POST", "/api/receipts/inbox", key="operator").json()["read"] == 1
    assert "r33-folder.png" in names(world) and tool(world, "dropbox")["problem"] is None


# ---------------------------------------------------------------------------------------------- a note that outlives what it is about
DAILY = "update tool_connection set settings = settings || '{\"daily\": true, \"policy\": {\"min_spend\": 5000, \"dead_spend\": 3000, \"budget_ceiling\": 20000}}'::jsonb where tool = 'meta_ads'"
POLICY = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}


def failed_daily_plan(world, monkeypatch) -> None:
    monkeypatch.setattr(world.ads, "_handle", answering(500, {"error": {"message": "An unexpected error has occurred.", "code": 2}}))
    put(world, DAILY)
    put(world, "delete from ad_plan")
    put(world, "update tool_connection set next_run_at = now(), problem = null where tool = 'meta_ads'")
    world.tick()
    world.until(lambda: tool(world, "meta_ads")["problem"], 90)
    monkeypatch.undo()


@pytest.mark.parametrize("daily", [False, True])
def test_a_plan_made_by_hand_takes_the_failed_daily_plan_off(world, connected, monkeypatch, daily):
    failed_daily_plan(world, monkeypatch)
    answer = world.call("POST", "/api/ads/plans", key="operator", json={"policy": POLICY, "daily": daily})
    assert answer.status_code == 201, answer.text
    assert tool(world, "meta_ads")["problem"] is None


def test_a_folder_that_is_no_longer_read_keeps_no_note_about_reading_it(world, connected, monkeypatch):
    world.dropbox.put("/receipts/inbox/r33-note.png", good_image(world, "r33-note.png"))
    monkeypatch.setattr(world.textract, "_handle", answering(400, DENIED))
    world.call("POST", "/api/receipts/inbox", key="operator")
    assert tool(world, "dropbox")["problem"]
    monkeypatch.undo()
    assert world.call("POST", "/api/tools/textract/disconnect").status_code == 200
    try:
        assert tool(world, "dropbox")["problem"] is None, "nothing reads the folder now, so nothing says it will be tried again"
    finally:
        assert world.call("POST", "/api/tools/textract", json={"fields": TOOL_FIELDS["textract"]}).status_code == 201


# ---------------------------------------------------------------------------------------------- a disconnected store's open disputes
def dispute(world, dispute_id: str, due: datetime | None, status: str = "NEEDS_RESPONSE") -> None:
    put(world, "insert into shopify_dispute (connection_id, dispute_id, tenant_id, order_id, type, status, amount, currency, initiated_at, evidence_due_by, order_name) "
               "values (%s, %s, %s, '900', 'CHARGEBACK', %s, 8400, 'USD', '2026-12-01T00:00:00Z', %s, '#1001')",
        world.store, dispute_id, world.tenant, status, None if due is None else due.strftime("%Y-%m-%dT%H:%M:%SZ"))


def test_a_disconnected_stores_dispute_with_its_date_still_ahead_is_said_until_that_date(world, connected):
    now = datetime.now(timezone.utc)
    dispute(world, "ahead", now + timedelta(days=2))
    dispute(world, "past", now - timedelta(days=2))
    dispute(world, "reviewed", now + timedelta(days=2), "UNDER_REVIEW")
    assert world.call("GET", "/api/disputes").json()["left"] == [], "a connected store's are in the queue"
    put(world, "update platform_connection set status = 'revoked' where id = %s", world.store)
    try:
        desk = world.call("GET", "/api/disputes").json()
        assert desk["queue"] == []
        (left,) = desk["left"]
        assert (left["dispute_id"], left["amount"], left["currency"], left["order_name"], left["bucket"]) == ("ahead", 8400, "USD", "#1001", "DUE_SOON"), left
        assert left["evidence_due_by"].startswith((now + timedelta(days=2)).strftime("%Y-%m-%d")) and left["store"], left
    finally:
        put(world, "update platform_connection set status = 'active' where id = %s", world.store)
        put(world, "delete from shopify_dispute")
