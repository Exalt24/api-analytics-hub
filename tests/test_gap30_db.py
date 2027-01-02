"""Gap review round 30, held through the running app: a promise to try again is kept, an answer that was lost is not said as "not done", a vendor's
failure names the vendor and what to do, and a day read only in part is said to be.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback.
"""
from __future__ import annotations

import base64
import io
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor
import time
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")
pytest.importorskip("uvicorn")
pptx = pytest.importorskip("pptx")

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
from app.report.deck import dump_deck  # noqa: E402
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402
from test_gap29_db import GOOD, down, filed_copies, lasting, queue, receipt, resolve, rules, shipment, sweep, turn, upload, waiting  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("gap30") / "app.log")
    for tool in ("track17", "clickup", "textract", "meta_page", "meta_ads"):
        answer = made.call("POST", "/api/tools/%s" % tool, json={"fields": TOOL_FIELDS[tool]})
        assert answer.status_code == 201, (tool, answer.text)
    assert made.call("POST", "/api/tools/dropbox", json={"fields": lasting(made)}).status_code == 201
    yield made
    made.stop()


@pytest.fixture(autouse=True)
def vendors_are_back(world):
    yield
    world.dropbox.broken.clear()
    world.ads.lose_answers = world.page.lose_answers = 0
    for fake in world.fakes:
        fake.faults.clear()


def put(world, sql: str, *args):
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (world.tenant,))
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else []


def remove(world, name: str) -> None:
    assert world.call("POST", "/api/receipts/%s/remove" % receipt(world, name)["id"]).status_code == 200


# ---------------------------------------------------------------------------------------------- F1: a promise to try again, on a file sent again
def test_a_receipt_removed_and_sent_again_gets_the_link_it_was_promised(world):
    world.dropbox.broken.add("sharing/")
    held = upload(world, "again.png", b"\x89PNG-again")
    assert held["filed_link"] is None and held["filing_problem"].endswith("It will be tried again."), held
    remove(world, "again.png")
    world.dropbox.broken.clear()
    back = upload(world, "again.png", b"\x89PNG-again")
    assert back["filed_link"] and back["filing_problem"] is None, back
    assert len(filed_copies(world, "again.png")) == 1


def test_a_receipt_removed_and_sent_again_without_dropbox_promises_nothing_and_is_filed_when_sent_after(world):
    world.dropbox.broken.add("files/upload")
    upload(world, "parked.png", b"\x89PNG-parked30")
    remove(world, "parked.png")
    assert world.call("POST", "/api/tools/dropbox/disconnect").status_code == 200
    world.dropbox.broken.clear()
    back = upload(world, "parked.png", b"\x89PNG-parked30")
    assert back["filing_problem"] is None and back["filed_path"] is None, back
    assert world.call("POST", "/api/tools/dropbox", json={"fields": lasting(world)}).status_code == 201
    assert upload(world, "parked.png", b"\x89PNG-parked30")["filed_path"]


@pytest.mark.parametrize("order, change", [("8801", "update shipment set created_at = now() - interval '200 days' where order_id = %s"),
                                           ("8802", "update shipment set tracking_status = 'Delivered', status = 'tracking' where order_id = %s")])
def test_a_tracking_status_the_clock_will_not_ask_about_again_is_not_promised(world, order, change):
    number = "RR%s00100CN" % order
    made = world.call("POST", "/api/shipments", json={"order_id": order, "tracking_number": number, "email": "a@example.test"}).json()
    assert made["status"] == "tracking", made
    world.track17.webhook_url = world.base + next(t for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == "track17")["connected"]["hook_path"]
    put(world, change, order)
    world.track17.set_status(number, "Delivered", "Delivered_Other")
    world.clickup.faults.extend([Fault(503, {"err": "down"})] * 100)
    assert world.track17.push(number) == 500
    note = shipment(world, order)["note"]
    assert note.startswith("A tracking status could not be handled yet. ClickUp") and "tried again" not in note, note


# ---------------------------------------------------------------------------------------------- F2: a press whose answer was lost
def asked(world, words: str) -> str:
    rules(world, False)
    comment = world.page.add_comment(world.page.add_post("Lamps"), words, from_id="9002")
    assert sweep(world).status_code == 200
    return comment


def test_a_hide_meta_applied_and_did_not_answer_is_read_back_and_said_as_done(world):
    spam = asked(world, "spam http://hide.example")
    world.page.lose_answers = 1
    out = resolve(world, spam, "hide")
    assert out["done"] is True and world.page.comments[spam]["is_hidden"], out


def test_a_hide_that_cannot_be_read_back_is_not_said_as_not_done_nor_as_a_rate_limit(world, monkeypatch):
    spam = asked(world, "spam http://hide2.example")
    monkeypatch.setattr(world.page, "answer", lambda seen: (500, {}, {"error": {"message": "An unexpected error has occurred.", "code": 2}}))
    out = resolve(world, spam, "hide")
    assert out["done"] is False, out
    assert "may or may not" in out["message"] and "slow down" not in out["message"] and "asked us to wait" not in out["message"] and "press" in out["message"].lower(), out


def test_a_delete_and_an_unhide_meta_applied_and_did_not_answer_are_read_back(world):
    gone = asked(world, "spam http://delete.example")
    world.page.lose_answers = 1
    out = resolve(world, gone, "delete")
    assert out["done"] is True and gone not in world.page.comments and gone not in queue(world), out
    back = asked(world, "spam http://unhide.example")
    assert resolve(world, back, "hide")["done"] is True
    world.page.lose_answers = 1
    shown = world.call("POST", "/api/comments/%s/unhide" % back, json={"confirm": True}).json()
    assert shown["done"] is True and not world.page.comments[back]["is_hidden"], shown


def test_a_delete_that_cannot_be_read_back_says_it_may_have_happened(world, monkeypatch):
    spam = asked(world, "spam http://delete2.example")
    monkeypatch.setattr(world.page, "answer", lambda seen: (500, {}, {"error": {"message": "An unexpected error has occurred.", "code": 2}}))
    out = resolve(world, spam, "delete")
    assert out["done"] is False and "may or may not have been deleted" in out["message"] and "press" in out["message"].lower(), out


def test_a_typed_reply_that_got_no_answer_keeps_its_warning_through_a_sweep(world, monkeypatch):
    rules(world, False)
    comment = world.page.add_comment(world.page.add_post("Rugs"), "is it wool?")
    assert sweep(world).status_code == 200
    real, sent = world.page.answer, []

    def lost(seen):  # the reply gets no usable answer, and neither does the look for it afterwards
        if seen.method == "POST":
            sent.append(seen.path)
        if sent:
            return 500, {}, {"error": {"message": "An unexpected error has occurred.", "code": 2}}
        return real(seen)

    monkeypatch.setattr(world.page, "answer", lost)
    out = resolve(world, comment, "reply", "Yes, wool.")
    assert out["done"] is False, out
    monkeypatch.undo()
    rules(world, False)
    assert sweep(world).status_code == 200
    held = queue(world)[comment]
    assert "may or may not have been posted" in held["reason"] and "POST" not in held["reason"] and "got no answer" not in held["reason"], held
    assert held["suggested_reply"] == "Yes, wool.", held


# ---------------------------------------------------------------------------------------------- F3: an ad plan whose answers were lost
def test_a_plan_with_an_unanswered_change_is_counted_as_unknown(world):
    made = world.call("POST", "/api/ads/campaigns", json={"name": "Winter", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}).json()
    adset = world.ads.add_adset(made["campaign_id"], daily_budget=1000, name="Shelves")
    winner, loser = world.ads.add_ad(adset), world.ads.add_ad(adset)
    for back in range(1, 15):
        day = (datetime.now(timezone.utc).date() - timedelta(days=back)).isoformat()
        world.ads.add_insight(winner, day, "10.00", purchases="2", value="60.00")
        world.ads.add_insight(loser, day, "10.00", purchases="0", value="0")
    policy = {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}
    plan = world.call("POST", "/api/ads/plans", json={"policy": policy, "daily": False}).json()
    world.ads.lose_answers = 5
    applied = world.call("POST", "/api/ads/plans/%s/apply" % plan["id"], json={"confirm": True}).json()
    assert applied["applied"] == 0 and applied["unknown"] >= 1 and any("may or may not have happened" in p for p in applied["problems"]), applied


# ---------------------------------------------------------------------------------------------- F4: a vendor's failure in words
NOT_WORDS = ("HTTP", "Error:", "RemoteProtocolError", "POST ", "GET ", "act_", "The vendor", "got no answer")


def plain(text: str) -> None:
    assert not [w for w in NOT_WORDS if w in text], text
    assert text[:1].isupper() and text[-1:] in ".!?", text


@pytest.mark.parametrize("status, body, said", [(429, {"__type": "ThrottlingException", "message": "Rate exceeded"}, "Amazon Textract asked us to slow down."),
                                                (500, {"__type": "InternalServerError", "message": "boom"}, "Amazon Textract could not be reached.")])
def test_a_receipt_textract_could_not_read_names_textract_and_says_to_wait(world, status, body, said):
    world.textract.faults.extend([Fault(status, body)] * 40)
    answer = world.call("POST", "/api/receipts", json={"name": "busy.png", "content_base64": base64.b64encode(b"\x89PNG-busy%d" % status).decode()})
    detail = answer.json()["detail"]
    assert answer.status_code == 424 and detail.startswith(said) and "Try again" in detail, answer.text
    plain(detail)


def test_a_campaign_whose_answer_was_lost_says_to_press_again_and_is_not_made_twice(world):
    body = {"name": "Spring", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}
    world.ads.lose_answers = 1
    answer = world.call("POST", "/api/ads/campaigns", json=body)
    detail = answer.json()["detail"]
    assert answer.status_code == 424 and "Meta did not answer" in detail and "may or may not have been made" in detail and "not made twice" in detail, answer.text
    plain(detail)
    logged = world.call("GET", "/api/ads").json()["writes"][0]
    assert logged["outcome"] == "UNKNOWN" and logged["detail"] == "Meta did not answer.", logged
    assert world.call("POST", "/api/ads/campaigns", json=body).json()["created"] is False
    assert [c["name"] for c in world.ads.campaigns.values()].count("Spring") == 1


def test_a_sweep_and_a_daily_plan_meta_could_not_serve_name_meta_and_what_comes_next(world):
    down_ = lambda seen: (500, {}, {"error": {"message": "An unexpected error has occurred.", "code": 2}})
    real_page, real_ads = world.page.answer, world.ads.answer
    world.page.answer, world.ads.answer = down_, down_
    try:
        assert sweep(world).status_code == 424
        problems = next(t for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == "meta_page")["connected"]["problem"]
        put(world, "update tool_connection set settings = settings || %s::jsonb where tool = 'meta_ads'",
            '{"daily": true, "policy": {"min_spend": 5000, "dead_spend": 3000, "budget_ceiling": 20000}}')
        put(world, "delete from ad_plan")
        put(world, "update tool_connection set next_run_at = now() where tool = 'meta_ads'")
        world.tick()
        daily = world.until(lambda: next(t for t in world.call("GET", "/api/tools").json()["tools"] if t["tool"] == "meta_ads")["connected"]["problem"], 90)
    finally:
        world.page.answer, world.ads.answer = real_page, real_ads
    assert problems == "The comments could not be read: Meta could not be reached. It will be tried again.", problems
    assert daily == "The daily plan failed: Meta could not be reached. It is tried again tomorrow.", daily


# ---------------------------------------------------------------------------------------------- live: a day read only in part, and a key held to a later month
def october(world) -> None:
    """September and October figures for the store; the last successful read was during 31 October, so that day is read only in part."""
    if put(world, "select 1 from sync_run where connection_id = %s and window_end = '2026-11-01'", world.store):
        return
    for month, days, orders in ((9, 30, 4), (10, 31, 5)):
        for day in range(1, days + 1):
            for key, value, currency in (("orders", orders, None), ("gross_sales", orders * 1000, "USD"), ("refunds", 0, "USD"), ("net_sales", orders * 1000, "USD")):
                put(world, "insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s, %s, %s, %s, %s, %s)",
                    world.tenant, world.store, key, date(2026, month, day), value, currency)
    put(world, "insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
        "values (%s, %s, 'manual', '2026-09-01', '2026-11-01', 'succeeded', '2026-10-31 09:00+00')", world.tenant, world.store)


def deck_of(content: bytes) -> str:
    return dump_deck(pptx.Presentation(io.BytesIO(content)))


def built(world, key="admin", name="gap30-october"):
    return world.call("POST", "/api/reports/monthly", key=key, headers={"Idempotency-Key": name}, json={"month": "2026-10", "as_of": "2026-11-05"})


def test_a_deck_does_not_call_a_day_read_in_part_covered(world):
    october(world)
    assert built(world).status_code == 200
    text = deck_of(world.call("GET", "/api/reports/monthly/2026-10/deck").content)
    assert "every day of October is covered" not in text, text
    assert "31 October was not read in full when this deck was made, so it is left out." in text and "Days with no data in October: Oct 31." in text, text


def test_a_key_held_to_october_is_given_no_september_figures_by_any_deck(world):
    october(world)
    assert built(world).status_code == 200
    assert world.call("POST", "/api/reports/monthly/2026-10/delivered").status_code == 200
    made = world.call("POST", "/api/access/keys", json={"label": "from october", "role": "operator", "reports_from": "2026-10"})
    assert made.status_code == 201, made.text
    world.keys["limited"] = made.json()["key"]
    full = deck_of(world.call("GET", "/api/reports/monthly/2026-10/download").content)
    assert "September 2026" in full, "the control: a key with no limit is shown the comparison"
    for answer in (built(world, key="limited"), built(world, key="limited", name="gap30-limited"), world.call("GET", "/api/reports/monthly/2026-10/deck", key="limited")):
        assert answer.status_code == 403 and "September" in answer.json()["detail"], answer.text
    own = world.call("GET", "/api/reports/monthly/2026-10/download", key="limited")
    assert own.status_code == 200, own.text
    text = deck_of(own.content)
    assert "September 2026" not in text and "from September" not in text and "9,000" not in text, text
    assert "This key sees reports from October 2026 on" in text, text
    assert put(world, "select count(*) from report_run where idempotency_key = 'gap30-limited'")[0][0] == 0


def test_searches_before_a_keys_first_month_are_not_shown_to_it(world):
    cid = str(uuid.uuid4())
    put(world, "insert into platform_connection (id, tenant_id, platform, external_account, credentials_enc) values (%s, %s, 'gsc', 'sc-domain:gap30.example', %s)", cid, world.tenant, b"x")
    today = datetime.now(timezone.utc).date()
    before = today.replace(day=1) - timedelta(days=1)
    put(world, "insert into search_top_row (tenant_id, connection_id, observed_on, dimension, key, clicks, impressions, position_milli) "
        "values (%s, %s, %s, 'query', 'old lamp', 9, 90, 1000)", world.tenant, cid, before)
    assert [r["query"] for r in world.call("GET", "/api/search").json()["top"]] == ["old lamp"]
    made = world.call("POST", "/api/access/keys", json={"label": "this month", "role": "viewer", "reports_from": today.strftime("%Y-%m")})
    world.keys["this month"] = made.json()["key"]
    held = world.call("GET", "/api/search", key="this month").json()
    assert held["top"] == [], held


def test_one_campaign_asked_for_twice_while_meta_is_slow_is_made_once(world, monkeypatch):
    answered = world.ads._handle

    def slowly(seen):
        if seen.method == "POST" and seen.path.endswith("/campaigns"):
            time.sleep(2)
        return answered(seen)

    monkeypatch.setattr(world.ads, "_handle", slowly)
    body = {"name": "Twice asked", "objective": "OUTCOME_SALES", "spend_cap": 500000, "confirm": True}
    with ThreadPoolExecutor(max_workers=2) as both:
        answers = [a.json() for a in both.map(lambda _: world.call("POST", "/api/ads/campaigns", json=body), range(2))]
    assert sorted(a["created"] for a in answers) == [False, True] and answers[0]["campaign_id"] == answers[1]["campaign_id"], answers
    assert [c["name"] for c in world.ads.campaigns.values()].count("Twice asked") == 1
