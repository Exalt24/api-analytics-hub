"""Texting from the request to the SMSC and back: the app, Postgres, and an SMPP session over a real socket with the stand-in."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.billing import ledger, wallet  # noqa: E402
from smsc_stand_in import StandInSmsc
from app.smsgate import smpp  # noqa: E402

AGENCY = "agency-key-for-tests-0123456789abcdef"
OURS, THEIRS_PERSON, OTHER_PERSON = "+15550100199", "+15550100001", "+15550100002"


@pytest.fixture(scope="module")
def smsc():
    with StandInSmsc() as server:
        yield server


@pytest.fixture(scope="module")
def world():
    keys, tenants = {}, {}
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "012_billing.sql", "028_billing_disputes.sql", "050_sms.sql", "060_sms_consent.sql", "067_sms_stop_campaign.sql", "077_sms_partial_send.sql", "080_sms_refund_due.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        for slug in ("texts", "other"):
            tenants[slug] = str(uuid.uuid4())
            cur.execute("select set_config('app.tenant_id', %s, false)", (tenants[slug],))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s)", (tenants[slug], slug, slug))
        cur.execute("select set_config('app.tenant_id', '', false)")
        for label, slug, role in (("admin", "texts", "admin"), ("operator", "texts", "operator"), ("viewer", "texts", "viewer"), ("other", "other", "admin")):
            keys[label] = generate_key()
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, %s)", (tenants[slug], hash_key(keys[label]), label, role))
    return {"keys": keys, "tenants": tenants}


@pytest.fixture(scope="module")
def client(world, smsc):
    saved = dict(os.environ)
    os.environ.update({"DATABASE_URL": DSN, "SMPP_HOST": "127.0.0.1", "SMPP_PORT": str(smsc.port), "SMPP_SYSTEM_ID": smsc.system_id,
                       "SMPP_PASSWORD": smsc.password, "AGENCY_KEY": AGENCY})
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))
    yield loop, c, fastapi_app
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()
    os.environ.clear()
    os.environ.update(saved)


def call(client, world, method, url, role="admin", **kw):
    loop, c, _ = client
    return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer %s" % world["keys"][role]}, **kw))


def turn(client):
    loop, _, app = client
    loop.run_until_complete(app.state.sms.run())


def state(client, world, key):
    return next(m for m in call(client, world, "get", "/api/sms").json()["messages"] if m["key"] == key)


def send(client, world, key, text="Your visit is tomorrow at ten.", to=THEIRS_PERSON, role="operator"):
    return call(client, world, "post", "/api/sms/messages", role=role, json={"from_number": OURS, "to_number": to, "text": text, "key": key})


def test_a_server_with_no_agency_key_says_so_and_never_blames_the_typed_one(client, world, smsc, monkeypatch):
    monkeypatch.delenv("AGENCY_KEY")
    refused = call(client, world, "post", "/api/sms/campaigns/visits/status", json={"status": "approved", "agency_key": AGENCY})
    assert refused.status_code == 403 and "This server has no agency key" in refused.json()["detail"], refused.text


def test_nothing_goes_until_the_registration_is_ruled_and_the_person_opted_in(client, world, smsc):
    post = lambda url, **body: call(client, world, "post", url, json=body)
    assert post("/api/sms/brands", brand_id="acme", type="low_volume_standard", tax_id="12-345").status_code == 201
    assert post("/api/sms/brands", brand_id="acme", type="low_volume_standard", tax_id="12-345").status_code == 422
    assert post("/api/sms/campaigns", campaign_id="visits", brand_id="acme", use_case="appointment reminders", marketing=False,
                opt_out_reply="You will get no more texts from us.", help_reply="Call us on 555-0100.").status_code == 201
    assert post("/api/sms/numbers", campaign_id="visits", number=OURS).status_code == 201
    assert call(client, world, "post", "/api/sms/numbers", role="other", json={"campaign_id": "visits", "number": OURS}).status_code == 422

    refused = send(client, world, "early")
    assert refused.status_code == 422 and "not approved" in refused.json()["detail"]
    assert post("/api/sms/campaigns/visits/status", status="approved", agency_key="wrong-" + AGENCY).status_code == 403
    assert post("/api/sms/campaigns/visits/status", status="approved", agency_key=AGENCY).status_code == 200
    assert "not verified" in send(client, world, "early").json()["detail"]
    assert post("/api/sms/brands/acme/status", status="verified", agency_key=AGENCY).status_code == 200
    assert "No opt-in" in send(client, world, "early").json()["detail"]
    assert post("/api/sms/opt-ins", campaign_id="visits", recipient=THEIRS_PERSON, time_zone="Mars/Base").status_code == 422
    assert post("/api/sms/opt-ins", campaign_id="nothing", recipient=THEIRS_PERSON).status_code == 404
    assert post("/api/sms/opt-ins", campaign_id="visits", recipient=THEIRS_PERSON).status_code == 201
    assert smsc.received == []


def test_a_text_is_queued_once_sent_over_smpp_and_marked_delivered(client, world, smsc):
    r = send(client, world, "first")
    assert r.status_code == 202, r.text
    again = send(client, world, "first")
    assert again.status_code == 202 and again.json()["already"] is True
    # the same key with other words, or to another number, is a different text: it is refused and never passed over in silence
    for other in ({"text": "Different words under the same key."}, {"to": "+15550009999"}):
        clash = send(client, world, "first", **other)
        assert clash.status_code == 409 and clash.json()["detail"] == "That send key was used for a different text, so nothing was queued."
    turn(client)
    turn(client)
    assert [(m.source, m.destination) for m in smsc.received] == [(OURS, THEIRS_PERSON)]
    sent = state(client, world, "first")
    assert (sent["state"], sent["segments"], sent["body"]) == ("delivered", 1, "Your visit is tomorrow at ten.")
    assert call(client, world, "get", "/api/sms", role="other").json()["messages"] == []
    assert send(client, world, "viewer-try", role="viewer").status_code == 403


def test_a_long_text_is_cut_into_joined_parts_and_counted_before_it_is_sent(client, world, smsc):
    long = "a" * 200
    assert call(client, world, "post", "/api/sms/segments", role="viewer", json={"text": long}).json() == {"segments": 2, "encoding": "gsm7"}
    before = len(smsc.received)
    assert send(client, world, "long", text=long).json()["segments"] == 2
    turn(client)
    turn(client)
    assert len(smsc.received) == before + 2
    assert state(client, world, "long")["state"] == "delivered"


def test_a_receipt_for_one_part_is_kept_while_the_other_part_still_waits(client, world, smsc):
    loop, _, _ = client
    smsc.refuse_parts = {2}
    assert send(client, world, "half", text="c" * 200).status_code == 202
    assert state(client, world, "half")["state"] == "queued"
    for _ in range(3):
        loop.run_until_complete(asyncio.sleep(1.2))
        turn(client)
    assert state(client, world, "half")["state"] == "delivered"


def test_a_text_queued_before_its_campaign_was_suspended_is_not_sent(client, world, smsc):
    before = len(smsc.received)
    tenant = world["tenants"]["texts"]
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values (%s, 'suspended-later', %s, %s, 'hello', 1)", (tenant, OURS, THEIRS_PERSON))
        conn.execute("update sms_campaign set status = 'suspended' where tenant_id = %s and campaign_id = 'visits'", (tenant,))
    try:
        turn(client)
        held = state(client, world, "suspended-later")
        assert (held["state"], held["detail"]) == ("dead", "campaign_not_approved") and len(smsc.received) == before
    finally:
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("update sms_campaign set status = 'approved' where tenant_id = %s and campaign_id = 'visits'", (tenant,))


def test_a_throttled_link_keeps_the_text_and_sends_it_on_a_later_turn(client, world, smsc):
    loop, _, app = client
    before = len(smsc.received)
    smsc.throttle_next = 1
    assert send(client, world, "slow").status_code == 202
    first = state(client, world, "slow")
    assert first["state"] == "queued" and len(smsc.received) == before
    loop.run_until_complete(asyncio.sleep(1.2))   # the pause the dispatcher takes after "throttled"
    turn(client)
    assert len(smsc.received) == before + 1
    assert state(client, world, "slow")["state"] in ("sent", "delivered")


def test_a_sender_started_again_finishes_a_partly_accepted_text_and_does_not_repeat_a_part(client, world, smsc):
    loop, _, app = client
    before = len(smsc.received)
    smsc.refuse_parts = {2}
    assert send(client, world, "long-restart", text="b" * 200).status_code == 202
    assert state(client, world, "long-restart")["state"] == "queued" and len(smsc.received) == before + 1
    for provider in app.state.sms.providers:
        provider._progress.clear()  # what a process that was started again holds
    loop.run_until_complete(asyncio.sleep(1.2))
    turn(client)
    parts = [r.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM][0] for r in smsc.received[before:]]
    assert parts == [1, 2], "part 1 once, then part 2"
    assert len({r.tlvs[smpp.TLV_SAR_MSG_REF_NUM] for r in smsc.received[before:]}) == 1
    assert state(client, world, "long-restart")["state"] in ("sent", "delivered")


def test_stop_is_obeyed_answered_once_and_start_undoes_it(client, world, smsc):
    before = len(smsc.received)
    smsc.send_inbound(THEIRS_PERSON, OURS, "STOP")
    turn(client)
    turn(client)
    over = call(client, world, "get", "/api/sms").json()
    assert over["opt_outs"] == 1 and over["inbound"][0]["body"] == "STOP"
    assert [m.destination for m in smsc.received[before:]] == [THEIRS_PERSON], "the confirmation, once"
    refused = send(client, world, "after-stop")
    assert refused.status_code == 422 and "STOP" in refused.json()["detail"]
    smsc.send_inbound(THEIRS_PERSON, OURS, "START")
    turn(client)
    assert send(client, world, "after-start").status_code == 202


def test_a_stop_holds_for_every_number_of_the_campaign_even_after_that_number_is_taken_off(client, world, smsc):
    second, person = "+1" + "5550100112", "+1" + "5550200444"
    post = lambda url, **body: call(client, world, "post", url, json=body)
    text = lambda frm, key: post("/api/sms/messages", from_number=frm, to_number=person, text="Your visit is tomorrow.", key=key)
    assert post("/api/sms/numbers", campaign_id="visits", number=second).status_code == 201
    assert post("/api/sms/opt-ins", campaign_id="visits", recipient=person).status_code == 201
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values (%s, 'waiting-b', %s, %s, 'hello', 1)",
                     (world["tenants"]["texts"], second, person))
        smsc.send_inbound(person, OURS, "STOP")
        conn.execute("update sms_message set not_before = now() + interval '1 hour' where key = 'waiting-b'")
    turn(client)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("update sms_message set not_before = now() where key = 'waiting-b'")
    turn(client)
    waiting = state(client, world, "waiting-b")
    assert (waiting["state"], waiting["detail"]) == ("dead", "opted_out")
    refused = text(second, "b-refused")
    assert refused.status_code == 422 and "STOP" in refused.json()["detail"]
    assert post("/api/sms/numbers/remove", number=OURS).status_code == 200
    assert text(second, "b-removed").status_code == 422
    row = next(c for c in call(client, world, "get", "/api/sms", params={"find": person}).json()["consents"] if c["campaign_id"] == "visits")
    assert row["stopped_by"] == "reply"
    assert post("/api/sms/opt-ins", campaign_id="visits", recipient=person).json()["stopped"] is True
    smsc.send_inbound(person, second, "START")
    turn(client)
    assert text(second, "b-start-again").status_code == 202
    turn(client)
    assert post("/api/sms/numbers", campaign_id="visits", number=OURS).status_code == 201


def test_a_stop_that_arrives_after_queueing_still_stops_the_text(client, world, smsc):
    loop, _, app = client
    assert call(client, world, "post", "/api/sms/opt-ins", json={"campaign_id": "visits", "recipient": OTHER_PERSON}).status_code == 201
    before = len(smsc.received)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values (%s, 'held', %s, %s, 'hello', 1)",
                     (world["tenants"]["texts"], OURS, OTHER_PERSON))
        conn.execute("insert into sms_opt_out (tenant_id, from_number, recipient) values (%s, %s, %s)", (world["tenants"]["texts"], OURS, OTHER_PERSON))
    turn(client)
    held = state(client, world, "held")
    assert (held["state"], held["detail"]) == ("dead", "opted_out")
    assert len(smsc.received) == before


def test_a_tenant_with_a_price_per_segment_pays_for_what_it_queues_and_gets_back_what_never_left(client, world, smsc):
    loop, _, app = client
    tenant = world["tenants"]["texts"]

    def balance():
        async def read():
            async with app.state.db.tenant(tenant) as conn:
                return await ledger.spendable(conn, tenant, "USD")
        return loop.run_until_complete(read())

    async def fund(amount):
        async with app.state.db.tenant(tenant) as conn:
            await wallet.top_up(conn, tenant, amount_minor=amount, currency="USD", provider_ref="test-topup")

    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
        conn.execute("insert into billing_usage_price (tenant_id, event_type, currency, unit_price_minor) values (%s, 'sms_segment', 'USD', 3)", (tenant,))
    post = lambda url, **body: call(client, world, "post", url, json=body)
    assert post("/api/sms/opt-ins", campaign_id="visits", recipient="+15550100003").status_code == 201

    broke = send(client, world, "no-money", to="+15550100003")
    assert broke.status_code == 422 and "balance" in broke.json()["detail"]
    loop.run_until_complete(fund(100))
    assert send(client, world, "paid", text="a" * 200, to="+15550100003").status_code == 202
    assert balance() == 94
    assert send(client, world, "paid", text="a" * 200, to="+15550100003").json()["already"] is True
    turn(client)
    assert balance() == 94, "a repeat of the same key is one charge"

    smsc.fail_status = 0x0000000B   # ESME_RINVDSTADR: retrying cannot help, so the text never leaves
    try:
        assert send(client, world, "bad-number", to="+15550100003").status_code == 202
        turn(client)
    finally:
        smsc.fail_status = None
    assert state(client, world, "bad-number")["state"] == "dead"
    assert balance() == 94, "what never left is paid back"


def sql(statement, *args):
    with psycopg.connect(DSN, autocommit=True) as conn:
        cur = conn.execute(statement, args or None)
        return cur.fetchall() if cur.description else []


def acked(smsc):
    return sum(1 for command, _, status in smsc.acks if command == 0x80000005 and status == 0)


def agree(client, world, to, campaign="visits", zone=None):
    return call(client, world, "post", "/api/sms/opt-ins", json={"campaign_id": campaign, "recipient": to, **({"time_zone": zone} if zone else {})})


def queue_row(world, key, to, age_hours=0):
    sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments, created_at) values (%s, %s, %s, %s, 'hello', 1, now() - make_interval(hours => %s))",
        world["tenants"]["texts"], key, OURS, to, age_hours)


def test_a_stop_the_database_cannot_take_is_not_acknowledged_and_holds_the_sending_until_it_is_stored(client, world, smsc):
    person = "+15550100011"
    assert agree(client, world, person).status_code == 201
    turn(client)
    before_acks, before_sent = acked(smsc), len(smsc.received)
    queue_row(world, "waiting-on-stop", person)
    sql("revoke insert on sms_inbound from sync_worker")
    try:
        smsc.send_inbound(person, OURS, "STOP")
        turn(client)
        turn(client)
        assert acked(smsc) == before_acks, "a STOP that is not stored must not be acknowledged"
        assert sql("select count(*) from sms_opt_out where recipient = %s", person) == [(0,)]
    finally:
        sql("grant insert on sms_inbound to sync_worker")
    turn(client)
    turn(client)
    assert sql("select count(*) from sms_opt_out where recipient = %s", person) == [(1,)]
    assert sql("select count(*) from sms_inbound where from_number = %s", person) == [(1,)]
    assert acked(smsc) > before_acks
    assert person not in [m.destination for m in smsc.received[before_sent + 1:]]
    # the text was claimed on the turn that read the STOP: whatever its fate then, nothing goes to them after it is stored
    later = send(client, world, "after-the-outage", to=person)
    assert later.status_code == 422 and "STOP" in later.json()["detail"]


def test_an_unreachable_provider_holds_the_text_without_using_attempts(client, world, smsc):
    _, _, app = client
    link = next(iter(app.state.sms.dispatcher._slots.values()))
    smpp_client = link.provider.client
    person = "+15550100012"
    assert agree(client, world, person).status_code == 201
    turn(client)
    port, before = smpp_client.port, len(smsc.received)
    with __import__("socket").socket() as closed:
        closed.bind(("127.0.0.1", 0))
        smpp_client.close()
        smpp_client.port = closed.getsockname()[1]
        try:
            assert send(client, world, "outage", to=person).status_code == 202
            for _ in range(7):
                link.down_until = 0
                sql("update sms_message set not_before = now() where key = 'outage'")
                turn(client)
            held = state(client, world, "outage")
            assert (held["state"], held["detail"]) == ("queued", "provider_unreachable")
            assert sql("select attempts from sms_message where key = 'outage'") == [(0,)]
        finally:
            smpp_client.port = port
    link.down_until = 0
    turn(client)
    turn(client)
    assert len(smsc.received) == before + 1
    sent = state(client, world, "outage")
    assert sent["state"] in ("sent", "delivered") and sent["detail"] == ""


def test_a_text_held_too_long_or_without_its_agreement_or_in_the_night_is_not_sent(client, world, smsc):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    post = lambda url, **body: call(client, world, "post", url, json=body)
    night = next(z for z in ("Etc/GMT+%d" % h if h >= 0 else "Etc/GMT%d" % h for h in range(-14, 13)) if not 8 <= datetime.now(ZoneInfo(z)).hour < 21)
    old, gone, sleeper = "+15550100013", "+15550100014", "+15550100015"
    for person in (old, gone):
        assert agree(client, world, person).status_code == 201
    assert post("/api/sms/campaigns", campaign_id="offers", brand_id="acme", use_case="offers", marketing=True,
                opt_out_reply="No more texts.", help_reply="Call 555-0100.").status_code == 201
    assert post("/api/sms/campaigns/offers/status", status="approved", agency_key=AGENCY).status_code == 200
    assert agree(client, world, sleeper, campaign="offers", zone=night).status_code == 201
    assert post("/api/sms/numbers", campaign_id="offers", number="+15550100198").status_code == 201
    turn(client)
    before = len(smsc.received)
    queue_row(world, "too-old", old, age_hours=13)
    queue_row(world, "no-agreement", gone)
    sql("delete from sms_opt_in where recipient = %s", gone)
    sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values (%s, 'asleep', '+15550100198', %s, 'sale', 1)",
        world["tenants"]["texts"], sleeper)
    turn(client)
    assert len(smsc.received) == before
    assert (state(client, world, "too-old")["state"], state(client, world, "too-old")["detail"]) == ("dead", "held_too_long")
    assert (state(client, world, "no-agreement")["state"], state(client, world, "no-agreement")["detail"]) == ("dead", "agreement_removed")
    assert (state(client, world, "asleep")["state"], state(client, world, "asleep")["detail"]) == ("queued", "quiet_hours")
    assert sql("select not_before > now() from sms_message where key = 'asleep'") == [(True,)]


def test_who_agreed_is_listed_and_staff_can_record_and_take_back_a_stop(client, world, smsc):
    post = lambda url, role="admin", **body: call(client, world, "post", url, role=role, json=body)
    consents = lambda find: call(client, world, "get", "/api/sms", params={"find": find}).json()["consents"]
    person = "+15550100021"
    assert agree(client, world, person, zone="America/New_York").json()["stopped"] is False
    first = consents("0100021")[0]
    assert (first["campaign_id"], first["time_zone"], first["stopped_at"]) == ("visits", "America/New_York", None)
    # recording again keeps the day first recorded and the time zone
    assert agree(client, world, person).status_code == 201
    again = consents("0100021")[0]
    assert (again["agreed_at"], again["time_zone"]) == (first["agreed_at"], "America/New_York")

    assert post("/api/sms/opt-outs", role="viewer", recipient=person).status_code == 403
    assert post("/api/sms/opt-outs", role="operator", recipient=person).status_code == 201
    assert consents("0100021")[0]["stopped_by"] == "staff"
    refused = send(client, world, "asked", to=person)
    assert refused.status_code == 422 and "asked to stop" in refused.json()["detail"]
    # a number added later is covered too
    assert sql("select from_number from sms_opt_out where recipient = %s", person) == [("*",)]
    assert post("/api/sms/opt-outs/remove", role="operator", recipient=person).status_code == 200
    assert send(client, world, "asked-undone", to=person).status_code == 202
    turn(client)

    # their own STOP is theirs to lift; START also lifts what staff recorded
    assert post("/api/sms/opt-outs", role="operator", recipient=person).status_code == 201
    smsc.send_inbound(person, OURS, "STOP")
    turn(client)
    assert post("/api/sms/opt-outs/remove", recipient=person).status_code == 200
    assert consents("0100021")[0]["stopped_by"] == "reply"
    only_theirs = post("/api/sms/opt-outs/remove", recipient=person)
    assert only_theirs.status_code == 409 and "START" in only_theirs.json()["detail"]
    assert post("/api/sms/opt-outs", recipient=person).status_code == 201
    smsc.send_inbound(person, OURS, "START")
    turn(client)
    assert consents("0100021")[0]["stopped_at"] is None

    assert post("/api/sms/opt-ins/remove", role="operator", campaign_id="visits", recipient=person).status_code == 200
    assert consents("0100021") == []
    assert post("/api/sms/opt-ins/remove", campaign_id="visits", recipient=person).status_code == 404
    assert call(client, world, "get", "/api/sms", role="other", params={"find": ""}).json()["consents"] == []


def test_a_reply_that_asks_to_stop_in_other_words_is_marked_until_it_is_recorded(client, world, smsc):
    person = "+15550100066"
    for words in ("Can I pick it up at 5?", "Stop please"):
        smsc.send_inbound(person, OURS, words)
    turn(client)

    def marked():
        replies = call(client, world, "get", "/api/sms", params={"find": "0100066"}).json()["inbound"]
        return {r["body"]: r["asks_to_stop"] for r in replies}

    assert marked() == {"Can I pick it up at 5?": False, "Stop please": True}
    assert call(client, world, "post", "/api/sms/opt-outs", role="operator", json={"recipient": person}).status_code == 201
    assert marked()["Stop please"] is False, "recorded, so nobody is asked again"
    assert call(client, world, "post", "/api/sms/opt-outs/remove", json={"recipient": person}).status_code == 200
    assert marked()["Stop please"] is True
    smsc.send_inbound(person, OURS, "Start.")
    turn(client)
    assert marked()["Stop please"] is False, "they have since asked to start again"


def test_a_number_written_with_spaces_brackets_and_dashes_is_taken(client, world, smsc):
    post = lambda url, **body: call(client, world, "post", url, json=body)
    plain = "+12025550141"
    agreed = agree(client, world, "+1 (202) 555-0141")
    assert agreed.status_code == 201 and agreed.json()["recipient"] == plain, agreed.text
    queued = send(client, world, "written-out", to="+1 202.555.0141")
    assert queued.status_code == 202, queued.text
    assert state(client, world, "written-out")["to_number"] == plain
    assert post("/api/sms/opt-outs", recipient="+1\u00a0(202)\u2011555\u20130186").json() == {"recipient": "+12025550186"}
    assert post("/api/sms/opt-outs", recipient="+44 (0)20 7946 0958").json() == {"recipient": "+442079460958"}
    found = call(client, world, "get", "/api/sms", params={"find": "+1 (202) 555-0141"}).json()
    assert [c["recipient"] for c in found["consents"]] == [plain]
    assert post("/api/sms/opt-ins/remove", campaign_id="visits", recipient="+1 (202) 555-0141").status_code == 200
    # no country code is still refused, and no tidying makes a word into a number
    for typed in ("(202) 555-0141", "+1 202 555 CALL", "+1 (202) 555-0141 ext 12"):
        refused = post("/api/sms/opt-outs", recipient=typed)
        assert refused.status_code == 422 and refused.json()["detail"][0]["type"] == "string_pattern_mismatch", typed
    turn(client)


def test_a_number_finds_its_own_texts_and_replies_and_older_ones_are_reached(client, world, smsc):
    tenant, asked, other = world["tenants"]["texts"], "+15550100077", "+15550100078"
    over = lambda **params: call(client, world, "get", "/api/sms", params=params).json()
    sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments, state, created_at) values (%s, 'old-ready', %s, %s, "
        "'your order is ready', 1, 'delivered', now() - interval '30 days')", tenant, OURS, asked)
    sql("insert into sms_inbound (tenant_id, from_number, to_number, body, received_at) values (%s, %s, %s, 'thanks', now() - interval '30 days')", tenant, asked, OURS)
    sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments, state) select %s, 'batch-' || n, %s, %s, 'batch', 1, 'delivered' "
        "from generate_series(1, 55) n", tenant, OURS, other)
    sql("insert into sms_inbound (tenant_id, from_number, to_number, body) select %s, %s, %s, 'ok ' || n from generate_series(1, 25) n", tenant, other, OURS)

    first = over()
    assert len(first["messages"]) == 50 and len(first["inbound"]) == 20 and first["older_texts"] is True and first["older_replies"] is True
    assert "old-ready" not in [m["key"] for m in first["messages"]]
    words = over(find="Maria")
    assert words["messages"] == [] and words["inbound"] == [] and words["consents"] == [], "letters are no part of a number"
    theirs = over(find="0100077")
    assert [m["key"] for m in theirs["messages"]] == ["old-ready"] and [m["body"] for m in theirs["inbound"]] == ["thanks"]
    assert theirs["older_texts"] is False and theirs["older_replies"] is False
    every = over(texts=500, replies=500)
    assert "old-ready" in [m["key"] for m in every["messages"]] and "thanks" in [m["body"] for m in every["inbound"]]
    assert every["older_texts"] is False and every["older_replies"] is False
    assert call(client, world, "get", "/api/sms", role="other", params={"find": "0100077"}).json()["messages"] == []


def test_a_save_made_from_an_older_screen_does_not_put_back_what_was_changed(client, world, smsc):
    post = lambda url, **body: call(client, world, "post", url, json=body)
    words = {"use_case": "reminders", "marketing": False, "opt_out_reply": "No more texts.", "help_reply": "Call 555-0100."}
    assert post("/api/sms/brands", brand_id="stale", type="low_volume_standard", tax_id="77-1").status_code == 201
    assert post("/api/sms/campaigns", campaign_id="older", brand_id="stale", **words).status_code == 201
    opened = dict(words)
    assert post("/api/sms/campaigns/older", **{**words, "opt_out_reply": "Stopped."}, seen=opened).status_code == 200
    late = post("/api/sms/campaigns/older", **{**words, "help_reply": "Call 555-0111."}, seen=opened)
    assert late.status_code == 409 and late.json()["detail"] == "Campaign older was changed since you saw it. Check it and save again."
    held = next(c for c in call(client, world, "get", "/api/sms").json()["campaigns"] if c["campaign_id"] == "older")
    assert (held["opt_out_reply"], held["help_reply"]) == ("Stopped.", "Call 555-0100.")
    assert post("/api/sms/campaigns/older", **{**words, "opt_out_reply": "Stopped.", "help_reply": "Call 555-0111."},
                seen={**words, "opt_out_reply": "Stopped."}).status_code == 200

    drawn = {"type": "low_volume_standard", "tax_id": "77-1"}
    assert post("/api/sms/brands/stale", type="low_volume_standard", tax_id="77-2", seen=drawn).status_code == 200
    late = post("/api/sms/brands/stale", type="standard", tax_id="77-1", seen=drawn)
    assert late.status_code == 409 and late.json()["detail"] == "Brand stale was changed since you saw it. Check it and save again."
    assert post("/api/sms/campaigns/older/remove").status_code == 200
    assert post("/api/sms/brands/stale/remove").status_code == 200


def test_a_brand_campaign_and_number_can_be_changed_and_taken_off(client, world, smsc):
    post = lambda url, role="admin", **body: call(client, world, "post", url, role=role, json=body)
    over = lambda: call(client, world, "get", "/api/sms").json()
    words = {"use_case": "reminders", "marketing": False, "opt_out_reply": "No more texts.", "help_reply": "Call 555-0100."}
    assert post("/api/sms/brands", brand_id="typo", type="low_volume_standard", tax_id="99-1").status_code == 201
    assert post("/api/sms/campaigns", campaign_id="wrong", brand_id="typo", **words).status_code == 201
    assert post("/api/sms/numbers", campaign_id="wrong", number="+15550100197").status_code == 201
    assert post("/api/sms/brands/typo/status", status="verified", agency_key=AGENCY).status_code == 200

    assert post("/api/sms/brands/typo", role="operator", type="standard", tax_id="99-2").status_code == 403
    assert post("/api/sms/brands/typo", type="low_volume_standard", tax_id="99-1").json()["status"] == "verified"
    changed = post("/api/sms/brands/typo", type="standard", tax_id="99-2")
    assert changed.status_code == 200 and changed.json()["status"] == "pending", "what was ruled on changed"
    assert post("/api/sms/brands/typo", type="standard").status_code == 422
    same_use = post("/api/sms/campaigns/wrong", **{**words, "help_reply": "Call 555-0111."})
    assert same_use.status_code == 200
    assert next(c for c in over()["campaigns"] if c["campaign_id"] == "wrong")["help_reply"] == "Call 555-0111."
    assert post("/api/sms/brands/nobody", type="standard", tax_id="1").status_code == 404

    assert post("/api/sms/brands/typo/remove").status_code == 409
    assert post("/api/sms/campaigns/wrong/remove").status_code == 409
    assert post("/api/sms/numbers/remove", role="operator", number="+15550100197").status_code == 403
    assert post("/api/sms/numbers/remove", number="+15550100197").status_code == 200
    assert post("/api/sms/campaigns/wrong/remove").status_code == 200
    assert post("/api/sms/brands/typo/remove").status_code == 200
    assert [b["brand_id"] for b in over()["brands"]] == ["acme"]
    assert post("/api/sms/brands/typo/remove").status_code == 404


def test_a_restart_in_the_middle_of_a_pass_leaves_all_but_the_texts_in_hand_queued(client, world, monkeypatch):
    loop, _, app = client
    tenant = world["tenants"]["texts"]
    with psycopg.connect(DSN, autocommit=True) as conn:
        for n in range(25):
            conn.execute("insert into sms_message (tenant_id, key, from_number, to_number, body, segments) values (%s, %s, %s, %s, 'hello', 1)",
                         (tenant, "many-%02d" % n, OURS, THEIRS_PERSON))

    class Killed(BaseException):
        pass

    def die():
        raise Killed

    monkeypatch.setattr(app.state.sms.dispatcher, "run_once", die)
    with pytest.raises(Killed):
        loop.run_until_complete(app.state.sms._send_due())
    with psycopg.connect(DSN, autocommit=True) as conn:
        found = dict(conn.execute("select state, count(*) from sms_message where key like 'many-%%' group by state").fetchall())
        assert found == {"sending": 10, "queued": 15}
        conn.execute("update sms_message set state = 'dead' where key like 'many-%%'")


def test_a_stop_delivered_again_is_kept_once_and_answered_once(client, world, smsc):
    """The link dropped before the acknowledgement, so the SMSC sends the same text again."""
    person = "+15550100031"
    assert agree(client, world, person).status_code == 201
    turn(client)
    before = len(smsc.received)
    for _ in range(2):
        smsc.send_inbound(person, OURS, "STOP")
        turn(client)
        turn(client)
    assert sql("select count(*) from sms_inbound where from_number = %s", person) == [(1,)]
    assert [m.destination for m in smsc.received[before:]] == [person]
    smsc.send_inbound(person, OURS, 'Stop')
    turn(client)
    turn(client)
    assert sql('select count(*) from sms_inbound where from_number = %s', person) == [(2,)], 'another reply is kept'
    assert [m.destination for m in smsc.received[before:]] == [person], 'and one confirmation was enough'


def test_a_refund_that_fails_is_made_on_a_later_pass_and_does_not_hold_up_the_others(client, world, smsc, monkeypatch):
    from app.billing import wallet

    loop, _, app = client
    tenant = world["tenants"]["texts"]
    real, calls = wallet.refund_usage, []

    async def once(conn, tenant_id, **kw):
        calls.append(kw["key"])
        if len(calls) == 1:
            raise ConnectionError("connection was closed in the middle of operation")
        return await real(conn, tenant_id, **kw)

    monkeypatch.setattr(wallet, "refund_usage", once)
    for key in ("owed-1", "owed-2"):
        sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments, created_at, charged_minor, charged_currency) "
            "values (%s, %s, %s, %s, 'hello', 1, now() - interval '13 hours', 3, 'USD')", tenant, key, OURS, "+15550100032")
    turn(client)
    assert sql("select count(*) from sms_message where key like 'owed-%%' and refund_due") == [(1,)], "one failed and is still owed, the other was made"
    turn(client)
    assert sql("select count(*) from sms_message where key like 'owed-%%' and refund_due") == [(0,)]
    assert sorted(calls) == ["sms-refund:owed-1", "sms-refund:owed-1", "sms-refund:owed-2"]


def test_a_help_text_delivered_again_is_answered_once(client, world, smsc):
    person = "+15550100041"
    assert agree(client, world, person).status_code == 201
    turn(client)
    before = len(smsc.received)
    for _ in range(2):
        smsc.send_inbound(person, OURS, "HELP")
        turn(client)
        turn(client)
    assert sql("select count(*) from sms_inbound where from_number = %s", person) == [(1,)]
    assert [m.destination for m in smsc.received[before:]] == [person]


def test_a_person_who_asks_to_be_erased_leaves_only_their_stop(client, world, smsc):
    person = "+15550100042"
    assert agree(client, world, person).status_code == 201
    assert send(client, world, "to-erase", text="Dear Maria, your follow up is Tuesday.", to=person).status_code == 202
    turn(client)
    turn(client)
    smsc.send_inbound(person, OURS, "It is Maria, born in May.")
    turn(client)
    smsc.send_inbound(person, OURS, "STOP")
    turn(client)
    turn(client)
    assert call(client, world, "post", "/api/sms/recipients/erase", role="operator", json={"recipient": person}).status_code == 403
    done = call(client, world, "post", "/api/sms/recipients/erase", json={"recipient": person})
    assert done.status_code == 200 and done.json()["replies"] == 2 and done.json()["texts"] >= 1 and done.json()["agreements"] == 1
    assert sql("select count(*) from sms_message where to_number = %s or body like '%%Maria%%'", person) == [(0,)]
    assert sql("select count(*) from sms_inbound where from_number = %s", person) == [(0,)]
    assert sql("select count(*) from sms_opt_out where recipient = %s", person) == [(1,)]
    assert call(client, world, "post", "/api/sms/recipients/erase", json={"recipient": "+15550100043"}).status_code == 404
    assert state(client, world, "to-erase")["body"] == "(erased)"


def test_a_text_given_up_after_one_part_went_is_refunded_for_the_rest_only(client, world, smsc, monkeypatch):
    from app.billing import wallet

    tenant = world["tenants"]["texts"]
    given = []

    async def note(conn, tenant_id, **kw):
        given.append((kw["key"], kw["amount_minor"]))

    monkeypatch.setattr(wallet, "refund_usage", note)
    sql("insert into sms_message (tenant_id, key, from_number, to_number, body, segments, created_at, charged_minor, charged_currency, partial) "
        "values (%s, 'half-gone', %s, %s, 'hello', 2, now() - interval '13 hours', 6, 'USD', %s::jsonb)", tenant, OURS, "+15550100044",
        '{"provider": "primary", "sar": 7, "parts": [[1, "a1", 1]]}')
    turn(client)
    assert given == [("sms-refund:half-gone", 3)]
    row = next(m for m in call(client, world, "get", "/api/sms?find=0044").json()["messages"] if m["key"] == "half-gone")
    assert (row["state"], row["parts_sent"], row["segments"]) == ("dead", 1, 2)


def test_a_stop_sent_to_a_number_since_unlinked_still_holds(client, world, smsc):
    person = "+15550100778"
    post = lambda url, **body: call(client, world, "post", url, json=body)
    assert agree(client, world, person).status_code == 201
    assert send(client, world, "gone-number-before-unlink", to=person).status_code == 202
    turn(client)
    assert post("/api/sms/numbers/remove", number=OURS).status_code == 200
    smsc.send_inbound(person, OURS, "STOP")
    turn(client)
    turn(client)
    assert post("/api/sms/numbers", campaign_id="visits", number=OURS).status_code == 201
    refused = send(client, world, "gone-number-after-unlink", to=person)
    assert refused.status_code == 422 and "STOP" in refused.json()["detail"], refused.text
    assert sql("select body from sms_inbound where from_number = %s", person) == [("STOP",)]
    smsc.send_inbound(person, OURS, "START")
    turn(client)
    assert send(client, world, "gone-number-after-start", to=person).status_code == 202
    turn(client)


def test_sends_at_the_same_moment_do_not_pass_the_daily_cap(client, world, smsc, monkeypatch):
    from app.smsgate import tendlc

    people = ["+1555010090%d" % n for n in range(8)]
    for person in people:
        assert agree(client, world, person).status_code == 201
    used = sql("select coalesce(sum(segments), 0) from sms_message where tenant_id = %s and to_number like '+1%%' and state <> 'dead' "
               "and (created_at at time zone 'utc')::date = (now() at time zone 'utc')::date", world["tenants"]["texts"])[0][0]
    monkeypatch.setattr(tendlc.Registry, "_daily_cap", staticmethod(lambda brand: used + 3))
    loop, c, _ = client
    headers = {"Authorization": "Bearer %s" % world["keys"]["operator"]}

    async def at_once():
        return await asyncio.gather(*[c.post("/api/sms/messages", headers=headers, json={"from_number": OURS, "to_number": person, "text": "Your visit is tomorrow.", "key": "cap-%d" % n})
                                      for n, person in enumerate(people)])

    codes = sorted(r.status_code for r in loop.run_until_complete(at_once()))
    assert codes == [202] * 3 + [422] * 5, codes
    turn(client)
