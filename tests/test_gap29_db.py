"""Gap review round 29, held through the running app: a Dropbox connection that outlives its access token, and every "it will be tried again" made true.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback. The Dropbox stand-in
issues and expires tokens as Dropbox's OAuth guide describes; it is not Dropbox.
"""
from __future__ import annotations

import base64
import os
import sys
import time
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

from app.connectors import dropbox_fake, textract_fake  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402

FOLDERS = {"inbox_folder": "/receipts/inbox", "filed_folder": "/receipts/filed", "share_links": "yes"}
GOOD = [textract_fake.field(n, v) for n, v in (("SUBTOTAL", "80.00"), ("TAX", "6.00"), ("TOTAL", "86.00"))]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap29") / "app.log")
    for tool in ("track17", "clickup", "textract", "meta_page"):
        answer = made.call("POST", "/api/tools/%s" % tool, json={"fields": TOOL_FIELDS[tool]})
        assert answer.status_code == 201, (tool, answer.text)
    yield made
    made.stop()


@pytest.fixture(autouse=True)
def vendors_are_back(world):
    yield
    world.dropbox.broken.clear()
    for fake in world.fakes:
        fake.faults.clear()


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


def connect(world, tool: str, fields: dict):
    return world.call("POST", "/api/tools/%s" % tool, json={"fields": fields})


def lasting(world, **extra) -> dict:
    return {"app_key": dropbox_fake.APP_KEY, "app_secret": dropbox_fake.APP_SECRET, "code": world.dropbox.approve(), **FOLDERS, **extra}


def short_lived(world) -> dict:
    return {"access_token": world.dropbox.generate(), "app_secret": dropbox_fake.APP_SECRET, **FOLDERS}


def tool(world, name: str) -> dict:
    return next(t for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == name)


def upload(world, name: str, data: bytes) -> dict:
    world.textract.load(data, GOOD)
    answer = world.call("POST", "/api/receipts", json={"name": name, "content_base64": base64.b64encode(data).decode()})
    assert answer.status_code == 200, answer.text
    return answer.json()


def receipt(world, name: str) -> dict:
    return next(r for r in world.call("GET", "/api/receipts").json()["receipts"] if r["name"] == name)


def turn(world) -> None:
    """A clock turn with every waiting filing due. The tick answers before its work is done, so this waits for the work: nothing due, nothing held."""
    put(world, "update receipt_unfiled set next_try_at = now()")
    world.tick()
    if tool(world, "dropbox")["connected"]:
        world.until(lambda: not put(world, "select 1 from receipt_unfiled where next_try_at <= now()") and not put(world, "select 1 from receipt where reading_until is not null"))
    else:
        time.sleep(1.5)


def filed_copies(world, name: str) -> list[str]:
    return [p for p in world.dropbox.files if p.startswith("/receipts/filed/") and name.split(".")[0] in p]


def waiting(world) -> int:
    return put(world, "select count(*) from receipt_unfiled")[0][0]


# ---------------------------------------------------------------------------------------------- F1: the connection outlives its access token
def test_a_code_from_dropbox_is_kept_as_a_refresh_token_and_the_folder_is_read_after_the_access_token_runs_out(world):
    answer = connect(world, "dropbox", lasting(world))
    assert answer.status_code == 201, answer.text
    assert tool(world, "dropbox")["connected"]["notice"] is None
    world.dropbox.expire()
    world.textract.load(b"\x89PNG-after-expiry", GOOD)
    world.dropbox.put("/receipts/inbox/after-expiry.png", b"\x89PNG-after-expiry")
    read = world.call("POST", "/api/receipts/inbox")
    assert read.status_code == 200 and read.json()["read"] == 1, read.text
    assert receipt(world, "after-expiry.png")["filed_path"], "filed with a renewed access token"
    world.dropbox.expire()
    assert upload(world, "later.png", b"\x89PNG-later")["filed_link"]
    assert tool(world, "dropbox")["connected"]["problem"] is None


def test_a_refresh_token_made_elsewhere_connects_too(world):
    fields = {"app_key": dropbox_fake.APP_KEY, "app_secret": dropbox_fake.APP_SECRET, "refresh_token": dropbox_fake.REFRESH, **FOLDERS}
    answer = connect(world, "dropbox", fields)
    assert answer.status_code == 201, answer.text
    world.dropbox.expire()
    assert upload(world, "made-elsewhere.png", b"\x89PNG-elsewhere")["filed_path"]


def test_a_code_already_used_or_a_missing_app_key_is_refused_in_words_and_nothing_changes(world):
    before = tool(world, "dropbox")["connected"]
    fields = lasting(world)
    assert connect(world, "dropbox", fields).status_code == 201
    used = connect(world, "dropbox", fields)
    assert used.status_code == 422 and "code" in used.json()["detail"] and "once" in used.json()["detail"], used.text
    no_key = connect(world, "dropbox", {k: v for k, v in lasting(world).items() if k != "app_key"})
    assert no_key.status_code == 422 and "App key" in no_key.json()["detail"], no_key.text
    nothing = connect(world, "dropbox", {"app_secret": dropbox_fake.APP_SECRET, **FOLDERS})
    assert nothing.status_code == 422 and "Code from Dropbox" in nothing.json()["detail"], nothing.text
    assert tool(world, "dropbox")["connected"]["problem"] is None and before is not None


def test_an_app_without_the_permissions_is_said_before_anything_is_kept(world):
    assert world.call("POST", "/api/tools/dropbox/disconnect").status_code == 200
    world.dropbox.scopes = "account_info.read files.metadata.read"
    try:
        answer = connect(world, "dropbox", lasting(world))
    finally:
        world.dropbox.scopes = dropbox_fake.SCOPES
    assert answer.status_code == 422 and "files.content.write" in answer.json()["detail"], answer.text
    assert tool(world, "dropbox")["connected"] is None


def test_a_connection_holding_only_an_access_token_still_works_says_it_will_run_out_and_is_mended_by_a_code(world):
    answer = connect(world, "dropbox", short_lived(world))
    assert answer.status_code == 201, answer.text
    assert "about four hours" in tool(world, "dropbox")["connected"]["notice"]
    assert upload(world, "still-works.png", b"\x89PNG-still")["filed_path"]
    world.dropbox.expire()
    held = upload(world, "stranded.png", b"\x89PNG-stranded")
    assert held["filed_path"] is None and "run out" in held["filing_problem"] and "code" in held["filing_problem"], held
    refused = world.call("POST", "/api/receipts/inbox")
    assert refused.status_code == 422, refused.text
    assert "run out" in tool(world, "dropbox")["connected"]["problem"]
    assert connect(world, "dropbox", lasting(world)).status_code == 201
    world.tick()
    world.until(lambda: receipt(world, "stranded.png")["filed_path"])
    assert receipt(world, "stranded.png")["filing_problem"] is None and waiting(world) == 0


# ---------------------------------------------------------------------------------------------- F2: a filing that failed is tried again
def test_a_receipt_dropbox_did_not_take_is_filed_by_the_clock_from_the_upload_and_from_the_folder(world):
    assert connect(world, "dropbox", lasting(world)).status_code == 201
    world.dropbox.broken.add("files/upload")
    held = upload(world, "taxi.png", b"\x89PNG-taxi")
    assert held["filed_path"] is None and held["filing_problem"] == "Dropbox could not be reached. It will be tried again.", held
    world.textract.load(b"\x89PNG-lunch", GOOD)
    world.dropbox.put("/receipts/inbox/lunch.png", b"\x89PNG-lunch")
    assert world.call("POST", "/api/receipts/inbox").status_code == 200
    turn(world)  # still down: they keep waiting
    assert waiting(world) == 2 and receipt(world, "lunch.png")["filed_path"] is None
    world.dropbox.broken.clear()
    turn(world)
    world.until(lambda: waiting(world) == 0)
    for name in ("taxi.png", "lunch.png"):
        assert receipt(world, name)["filed_path"] and receipt(world, name)["filing_problem"] is None and receipt(world, name)["filed_link"], receipt(world, name)
        assert len(filed_copies(world, name)) == 1


def test_an_upload_that_landed_though_every_answer_was_lost_is_found_not_filed_twice(world):
    world.dropbox.lose_on.append("files/upload")
    world.dropbox.broken.add("files/list_folder")
    held = upload(world, "landed.png", b"\x89PNG-landed")
    assert held["filed_path"] is None and waiting(world) == 1, held
    world.dropbox.broken.clear()
    turn(world)
    world.until(lambda: receipt(world, "landed.png")["filed_path"])
    assert len(filed_copies(world, "landed.png")) == 1


def test_a_link_dropbox_did_not_make_is_said_as_such_and_made_later(world):
    world.dropbox.broken.add("sharing/")
    held = upload(world, "linkless.png", b"\x89PNG-linkless")
    assert held["filed_path"] and held["filed_link"] is None
    assert held["filing_problem"].startswith("The file is filed, but no shared link was made.") and held["filing_problem"].endswith("It will be tried again."), held
    world.dropbox.broken.clear()
    turn(world)
    world.until(lambda: receipt(world, "linkless.png")["filed_link"])
    assert receipt(world, "linkless.png")["filing_problem"] is None and len(filed_copies(world, "linkless.png")) == 1 and waiting(world) == 0


def test_a_removed_receipt_is_not_filed_and_a_disconnect_stops_promising(world):
    world.dropbox.broken.add("files/upload")
    gone = upload(world, "removed.png", b"\x89PNG-removed")
    upload(world, "parked.png", b"\x89PNG-parked")
    assert world.call("POST", "/api/receipts/%s/remove" % gone["id"]).status_code == 200
    assert waiting(world) == 1
    assert world.call("POST", "/api/tools/dropbox/disconnect").status_code == 200
    assert receipt(world, "parked.png")["filing_problem"] == "Dropbox is not connected. The file is filed when Dropbox is connected again."
    world.dropbox.broken.clear()
    turn(world)
    assert not filed_copies(world, "removed.png") and not filed_copies(world, "parked.png")
    assert connect(world, "dropbox", lasting(world)).status_code == 201
    turn(world)
    world.until(lambda: receipt(world, "parked.png")["filed_path"])
    assert not filed_copies(world, "removed.png")


def test_a_receipt_removed_while_it_is_being_filed_leaves_nothing_waiting(world, monkeypatch):
    real = world.dropbox.answer
    removed = []

    def remove_then_fail(seen):
        if seen.path.endswith("files/upload"):
            if not removed:
                rid = str(put(world, "select id from receipt where name = 'raced.png'")[0][0])
                removed.append(world.call("POST", "/api/receipts/%s/remove" % rid).status_code)
            return 500, {}, {"error_summary": "down/"}
        return real(seen)

    assert connect(world, "dropbox", lasting(world)).status_code == 201
    monkeypatch.setattr(world.dropbox, "answer", remove_then_fail)
    before = waiting(world)
    world.textract.load(b"\x89PNG-raced", GOOD)
    world.call("POST", "/api/receipts", json={"name": "raced.png", "content_base64": base64.b64encode(b"\x89PNG-raced").decode()})
    assert removed == [200] and waiting(world) == before


# ---------------------------------------------------------------------------------------------- F3: a press is not repeated by itself
def sweep(world):
    return world.call("POST", "/api/comments/sweep")


def queue(world) -> dict:
    return {c["comment_id"]: c for c in world.call("GET", "/api/comments").json()["queue"]}


def resolve(world, comment: str, action: str, text: str | None = None) -> dict:
    answer = world.call("POST", "/api/comments/%s/resolve" % comment, json={"action": action, "text": text, "confirm": True})
    assert answer.status_code == 200, answer.text
    return answer.json()


def rules(world, auto: bool):
    held = {"reply_rules": [{"name": "ship", "keywords": ["ship"], "reply": "Yes, we do."}]}
    assert world.call("POST", "/api/comments/rules", json={"rules": held, "auto": auto, "confirm": auto}).status_code == 200


def down(seen_method: str, world, monkeypatch):
    real = world.page.answer

    def fail(seen):
        if seen.method == seen_method:
            return 500, {}, {"error": {"message": "temporarily unavailable", "code": 2}}
        return real(seen)

    monkeypatch.setattr(world.page, "answer", fail)


def test_a_reply_a_person_pressed_that_meta_could_not_take_says_to_press_again_and_keeps_the_words(world, monkeypatch):
    rules(world, False)
    post = world.page.add_post("Mugs")
    asked = world.page.add_comment(post, "how much is it?")
    spam = world.page.add_comment(post, "free http://spam.example", from_id="9002")
    assert sweep(world).status_code == 200
    down("GET", world, monkeypatch)
    out = resolve(world, asked, "reply", "It is 450.")
    assert out["done"] is False, out
    assert out["message"] == "The reply was not posted: Meta could not be reached. Nothing sends it by itself, so press Post reply again in a few minutes.", out
    monkeypatch.undo()
    down("POST", world, monkeypatch)
    hidden = resolve(world, spam, "hide")
    assert "will be tried" not in hidden["message"], hidden
    monkeypatch.undo()
    assert sweep(world).status_code == 200
    held = queue(world)[asked]
    assert held["reason"] == "The reply was not posted: Meta could not be reached. Your words are kept in the box." and held["suggested_reply"] == "It is 450.", held
    assert not world.page.replies_by_page(asked)
    assert resolve(world, asked, "reply", held["suggested_reply"])["done"] is True


def test_an_automatic_reply_promises_another_try_only_while_one_is_coming(world, monkeypatch):
    rules(world, False)
    post = world.page.add_post("Boxes")
    ship = world.page.add_comment(post, "do you ship?", from_id="9003")
    assert sweep(world).status_code == 200
    real = world.page.answer

    def no_look(seen):
        if seen.method == "GET" and ship in seen.path:
            return 500, {}, {"error": {"message": "temporarily unavailable", "code": 2}}
        return real(seen)

    monkeypatch.setattr(world.page, "answer", no_look)
    rules(world, True)
    assert sweep(world).status_code == 200
    assert queue(world)[ship]["reason"] == "The automatic reply was not posted: Meta could not be reached. It will be tried again.", queue(world)[ship]
    rules(world, False)
    assert queue(world)[ship]["reason"] == "The automatic reply was not posted: Meta could not be reached.", queue(world)[ship]
    rules(world, True)
    monkeypatch.undo()
    assert sweep(world).status_code == 200
    assert len(world.page.replies_by_page(ship)) == 1 and ship not in queue(world)
    rules(world, False)


# ---------------------------------------------------------------------------------------------- F4: a shipment the hub gave up on
def shipment(world, order: str) -> dict:
    return next(s for s in world.call("GET", "/api/shipments").json()["shipments"] if s["order_id"] == order)


def test_an_order_given_up_on_says_so_and_what_to_press(world):
    world.track17.faults.extend([Fault(503, {"code": 503})] * 200)
    first = world.call("POST", "/api/shipments", json={"order_id": "8001", "tracking_number": "RR800100100CN", "email": "a@example.test"}).json()
    assert first["note"] == "17TRACK could not be reached. It will be tried again.", first
    # a service that is down is tried 80 times over three days (test_gap33_db.py): this is the last of them
    put(world, "update shipment set attempts = 79, updated_at = now() - interval '2 hours' where order_id = '8001'")
    world.tick()
    world.until(lambda: put(world, "select 1 from shipment where order_id = '8001' and attempts = 80 and lease_until is null"))
    held = shipment(world, "8001")
    assert held["status"] == "failed"
    assert held["note"] == "17TRACK could not be reached. The hub stopped after 80 tries: press Try again.", held
    world.track17.faults.clear()
    again = world.call("POST", "/api/shipments", json={"order_id": "8001", "tracking_number": "RR800100100CN", "email": "a@example.test"}).json()
    assert again["status"] == "tracking", again


def test_nothing_a_person_presses_ever_promises_to_try_again_by_itself(world, monkeypatch):
    """Every by-hand write to the Page, with Meta unreachable, and the failure sentence itself: only a path that something repeats may promise it."""
    from app.automations.words import why
    from app.connectors.base import RateLimited
    from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError

    for fault in (ApiError(503, ["down"], retryable=True), ApiError(500, ["down"]), OutcomeUnknown("no answer"), RateLimitedError(5, ["slow"]), RateLimited("transport"),
                  httpx.ConnectError("refused"), AuthError(401, ["bad"])):
        assert "tried again" not in why("Meta", fault), (fault, why("Meta", fault))

    rules(world, False)
    post = world.page.add_post("Cups")
    asked = world.page.add_comment(post, "how big is it?")
    hide_me = world.page.add_comment(post, "spam http://a.example", from_id="9002")
    delete_me = world.page.add_comment(post, "spam http://b.example", from_id="9002")
    shown = world.page.add_comment(post, "spam http://c.example", from_id="9002")
    assert sweep(world).status_code == 200
    assert resolve(world, shown, "hide")["done"] is True
    real = world.page.answer
    monkeypatch.setattr(world.page, "answer", lambda seen: (500, {}, {"error": {"message": "temporarily unavailable", "code": 2}}))
    said = [resolve(world, asked, "reply", "Small."), resolve(world, hide_me, "hide"), resolve(world, delete_me, "delete"),
            world.call("POST", "/api/comments/%s/unhide" % shown, json={"confirm": True}).json()]
    monkeypatch.setattr(world.page, "answer", real)
    for out in said:
        assert out["done"] is False, out
        assert "tried again" not in out["message"] and "press" in out["message"].lower(), out
