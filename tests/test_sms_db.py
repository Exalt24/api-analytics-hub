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
from smsc_stand_in import StandInSmsc  # noqa: E402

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
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "012_billing.sql", "028_billing_disputes.sql", "050_sms.sql"):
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
