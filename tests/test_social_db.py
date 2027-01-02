"""Social publishing through the app, the database and HTTP stand-ins for Bluesky and Pinterest."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import uuid
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402
from app.social import service  # noqa: E402
from app.api import social as social_api  # noqa: E402
from social_stand_in import SocialStandIn  # noqa: E402


@pytest.fixture(scope="module")
def networks():
    with SocialStandIn() as server:
        yield server


@pytest.fixture(scope="module")
def world(networks):
    keys, tenants = {}, {}
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("drop schema if exists public cascade; create schema public")
        for name in ("001_init.sql", "002_control_plane.sql", "003_api_keys.sql", "004_observability.sql", "052_social.sql", "075_social_sign_in.sql", "076_renewal_turns.sql", "083_social_reposts.sql"):
            cur.execute((ROOT / "migrations" / name).read_text(encoding="utf-8"))
        for slug in ("posts", "other"):
            tenants[slug] = str(uuid.uuid4())
            cur.execute("select set_config('app.tenant_id', %s, false)", (tenants[slug],))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s)", (tenants[slug], slug, slug))
        for label, slug, role in (("admin", "posts", "admin"), ("viewer", "posts", "viewer"), ("other", "other", "admin")):
            keys[label] = generate_key()
            cur.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, %s)", (tenants[slug], hash_key(keys[label]), label, role))
    return {"keys": keys, "tenants": tenants}


@pytest.fixture(scope="module")
def client(world, networks):
    saved = dict(os.environ)
    os.environ.update({"DATABASE_URL": DSN, "BLUESKY_SERVICE": networks.url, "PINTEREST_API_BASE": networks.url + "/v5",
                       # the image host is the stand-in too, on 127.0.0.1 over http
                       "ALLOW_PRIVATE_CONNECTOR_HOSTS": "1", "CREDENTIAL_KEYS": "1:%s" % generate_crypto_key()})
    os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")
    from app.api.main import app as fastapi_app

    # a Pin's image address must be https, which the stand-in does not speak: those addresses answer here and nothing leaves the machine
    real = service._image
    patch = pytest.MonkeyPatch()
    patch.setattr(service, "_image", lambda url, *rest: (b"", "image/png") if url.startswith("https://cdn.example.com/") else real(url, *rest))

    loop = asyncio.new_event_loop()
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test")
    stack = AsyncExitStack()
    loop.run_until_complete(stack.enter_async_context(fastapi_app.router.lifespan_context(fastapi_app)))

    def call(method, url, role="admin", **kw):
        return loop.run_until_complete(getattr(c, method)(url, headers={"Authorization": "Bearer " + world["keys"][role]}, **kw))

    call.turn = lambda: loop.run_until_complete(fastapi_app.state.run_due())
    call.publish = lambda: loop.run_until_complete(service.publish_due(fastapi_app.state.worker_db))
    call.loop, call.worker = loop, lambda: fastapi_app.state.worker_db
    call.tick = lambda: loop.run_until_complete(c.post("/api/webhooks/tick", headers={"Authorization": "Bearer timer-secret"})).json()
    yield call
    loop.run_until_complete(stack.aclose())
    loop.run_until_complete(c.aclose())
    loop.close()
    patch.undo()
    os.environ.clear()
    os.environ.update(saved)


def _run(statement):
    with psycopg.connect(DSN, autocommit=True) as conn:
        assert conn.execute(statement).rowcount > 0, statement


def connect(call, network, **fields):
    return call("post", "/api/social/accounts", json={"network": network, "fields": fields})


def posts(call):
    return call("get", "/api/social").json()["posts"]


def account(call, network):
    return next(a["id"] for a in call("get", "/api/social").json()["accounts"] if a["network"] == network)


def test_a_wrong_password_is_refused_at_connect_and_nothing_is_kept(client, networks):
    refused = connect(client, "bluesky", handle="shop.bsky.social", app_password="wrong")
    assert refused.status_code == 422
    assert connect(client, "bluesky", handle="shop.bsky.social").status_code == 422
    assert client("get", "/api/social").json()["accounts"] == []
    assert connect(client, "bluesky", handle="shop.bsky.social", app_password="app-pass").status_code == 201
    stored = client("get", "/api/social").json()
    assert [a["account"] for a in stored["accounts"]] == ["shop.bsky.social"] and "app-pass" not in json.dumps(stored)
    # the same profile typed with its @ and in capitals is the same account, not a second one
    assert connect(client, "bluesky", handle="@Shop.Bsky.social", app_password="app-pass").status_code == 201
    assert [a["account"] for a in client("get", "/api/social").json()["accounts"]] == ["shop.bsky.social"]
    assert client("get", "/api/social", role="other").json()["accounts"] == []
    assert client("post", "/api/social/posts", role="viewer", json={"account_id": account(client, "bluesky"), "text": "no"}).status_code == 403


def test_a_post_for_now_goes_once_with_its_link_and_one_for_later_waits(client, networks):
    bsky = account(client, "bluesky")
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "x" * 301}).status_code == 422
    long = client("post", "/api/social/posts", json={"account_id": bsky, "text": "x" * 352})
    assert long.status_code == 422 and "This one is 52 over." in long.json()["detail"]
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "tomorrow", "publish_at": later}).status_code == 202
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "Open late today", "link": "https://example.com/hours"}).status_code == 202
    client.turn()
    client.turn()
    assert [r["text"] for r in networks.bluesky_records] == ["Open late today https://example.com/hours"]
    states = {p["text"]: p["state"] for p in posts(client)}
    assert states == {"Open late today": "published", "tomorrow": "queued"}
    waiting = next(p for p in posts(client) if p["state"] == "queued")
    assert client("post", "/api/social/posts/%s/cancel" % waiting["id"]).status_code == 200
    assert client("post", "/api/social/posts/%s/cancel" % waiting["id"]).status_code == 409


def test_a_pin_keeps_the_rotated_refresh_token_and_a_refusal_is_said(client, networks):
    assert connect(client, "pinterest", board_id="b1", client_id="id", client_secret="secret", refresh_token="r-1").status_code == 201
    pins = account(client, "pinterest")
    assert client("post", "/api/social/posts", json={"account_id": pins, "text": "no picture"}).status_code == 422
    body = {"account_id": pins, "text": "Spring range", "title": "Spring", "image_url": "https://cdn.example.com/a.png"}
    assert client("post", "/api/social/posts", json=body).status_code == 202
    client.turn()
    assert networks.pins[0]["board_id"] == "b1" and networks.pins[0]["title"] == "Spring"
    assert networks.refresh_tokens_seen == ["r-1", "r-2"], "each use sends the token the last one handed back"
    networks.refuse_pins = True
    client("post", "/api/social/posts", json={**body, "text": "refused one"})
    client.turn()
    refused = next(p for p in posts(client) if p["text"] == "refused one")
    assert refused["state"] == "failed" and "403" in refused["detail"]


def test_a_server_error_on_the_create_call_is_unknown_since_the_post_may_be_up(client, networks):
    pin = {"account_id": account(client, "pinterest"), "title": "Summer", "image_url": "https://cdn.example.com/b.png"}
    note = {"account_id": account(client, "bluesky")}
    networks.refuse_pins, networks.answer_after_post = False, 502
    for body in ({**note, "text": "blue maybe"}, {**pin, "text": "pin maybe"}):
        assert client("post", "/api/social/posts", json=body).status_code == 202
    client.turn()
    networks.answer_after_post = None
    states = {p["text"]: (p["state"], p["detail"]) for p in posts(client)}
    assert states["blue maybe"][0] == states["pin maybe"][0] == "unknown"
    assert "502" in states["pin maybe"][1] and "may be up" in states["pin maybe"][1]
    assert networks.pins[-1]["title"] == "Summer"  # it was made, which is why it is not called failed

    # the same answer before anything was asked to be made is a plain failure
    networks.token_status = 503
    client("post", "/api/social/posts", json={**pin, "text": "never asked"})
    client.turn()
    networks.token_status = None
    never = next(p for p in posts(client) if p["text"] == "never asked")
    assert never["state"] == "queued" and "tried again" in never["detail"]
    _run("update social_post set state = 'cancelled' where text = 'never asked'")


def test_no_answer_before_the_post_is_made_is_a_failure_and_a_lost_answer_after_it_is_unknown(client, networks):
    pin = {"account_id": account(client, "pinterest"), "title": "Autumn", "image_url": "https://cdn.example.com/c.png"}
    note = {"account_id": account(client, "bluesky")}

    def sent(label, lost):
        networks.lost = lost
        for body in ({**note, "text": "blue " + label}, {**pin, "text": "pin " + label}):
            assert client("post", "/api/social/posts", json=body).status_code == 202
        client.turn()
        networks.lost = set()
        found = {p["text"]: (p["state"], p["detail"]) for p in posts(client)}
        return found["blue " + label], found["pin " + label]

    made = len(networks.bluesky_records), len(networks.pins)
    blue, pinned = sent("unreached", {"/xrpc/com.atproto.server.createSession", "/v5/oauth/token"})
    assert blue == ("queued", "Bluesky did not answer; it is tried again in a few minutes")
    assert pinned == ("queued", "Pinterest did not answer; it is tried again in a few minutes")
    assert (len(networks.bluesky_records), len(networks.pins)) == made
    # not again until the pause is over, and no longer once the post is long past its time
    client.turn()
    assert (len(networks.bluesky_records), len(networks.pins)) == made
    _run("update social_post set claimed_at = now() - interval '6 minutes' where state = 'queued'")
    client.turn()
    assert (len(networks.bluesky_records), len(networks.pins)) == (made[0] + 1, made[1] + 1)
    networks.lost = {"/xrpc/com.atproto.server.createSession"}
    assert client("post", "/api/social/posts", json={**note, "text": "too late"}).status_code == 202
    _run("update social_post set publish_at = now() - interval '2 hours', claimed_at = now() - interval '6 minutes' where text = 'too late'")
    client.turn()
    networks.lost = set()
    late = next(p for p in posts(client) if p["text"] == "too late")
    assert (late["state"], late["detail"]) == ("failed", "Bluesky did not answer")
    made = len(networks.bluesky_records), len(networks.pins)

    blue, pinned = sent("lost", {"/xrpc/com.atproto.repo.createRecord", "/v5/pins"})
    assert blue[0] == pinned[0] == "unknown"
    assert "may be up" in blue[1] and "may be up" in pinned[1]
    assert (len(networks.bluesky_records), len(networks.pins)) == (made[0] + 1, made[1] + 1)


def test_disconnecting_cancels_what_was_waiting(client, networks):
    bsky = account(client, "bluesky")
    later = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    client("post", "/api/social/posts", json={"account_id": bsky, "text": "never", "publish_at": later})
    assert client("post", "/api/social/accounts/%s/remove" % bsky).status_code == 200
    assert next(p for p in posts(client) if p["text"] == "never")["state"] == "cancelled"
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "after"}).status_code == 404


class ClockStandIn:
    """Stands in for the clock worker: keeps what the hub tells it."""

    def __enter__(self):
        told = self.told = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                told.append((self.headers["authorization"], body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%s" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def test_the_clock_worker_is_told_when_a_post_waits_and_the_tick_says_when_the_next_one_is_due(client, networks, monkeypatch):
    assert connect(client, "bluesky", handle="clock.bsky.social", app_password="app-pass").status_code == 201
    bsky = next(a["id"] for a in client("get", "/api/social").json()["accounts"] if a["account"] == "clock.bsky.social")
    for p in posts(client):
        if p["state"] == "queued":
            client("post", "/api/social/posts/%s/cancel" % p["id"])
    monkeypatch.setenv("TICK_SECRET", "timer-secret")
    assert client.tick()["next_due"] is None

    with ClockStandIn() as clock:
        monkeypatch.setenv("CLOCK_URL", clock.url)
        later, sooner = (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=h) for h in (30, 3))
        for when in (later, sooner):
            queued = client("post", "/api/social/posts", json={"account_id": bsky, "text": "on time", "publish_at": when.isoformat()})
            assert queued.status_code == 202
        assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "now"}).status_code == 202
        assert [(who, datetime.fromisoformat(body["at"])) for who, body in clock.told] == [("Bearer timer-secret", later), ("Bearer timer-secret", sooner)]
    assert datetime.fromisoformat(client.tick()["next_due"]) == sooner

    # a clock that cannot be reached loses nothing: the post is queued, and the next tick says when it is due
    monkeypatch.setenv("CLOCK_URL", "http://127.0.0.1:9")
    soonest = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "soonest", "publish_at": soonest.isoformat()}).status_code == 202
    assert datetime.fromisoformat(client.tick()["next_due"]) == soonest


def test_a_time_already_past_is_refused_and_a_minute_just_gone_means_now(client, networks):
    bsky = next(a["id"] for a in client("get", "/api/social").json()["accounts"] if a["account"] == "clock.bsky.social")
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    refused = client("post", "/api/social/posts", json={"account_id": bsky, "text": "a mistyped day", "publish_at": yesterday})
    assert refused.status_code == 422 and refused.json()["detail"] == "That time has already passed."
    assert "a mistyped day" not in [p["text"] for p in posts(client)]
    before = datetime.now(timezone.utc)
    just = (before - timedelta(seconds=50)).isoformat()
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "this minute", "publish_at": just}).status_code == 202
    assert datetime.fromisoformat(next(p for p in posts(client) if p["text"] == "this minute")["publish_at"]) >= before - timedelta(seconds=2)


def test_a_published_post_carries_the_address_a_person_can_open(client, networks):
    client.turn()
    published = {p["network"]: p for p in posts(client) if p["state"] == "published"}
    number = published["bluesky"]["result"].rsplit("/", 1)[1]
    assert published["bluesky"]["url"] == "https://bsky.app/profile/did:plc:stand-in/post/" + number
    assert published["pinterest"]["url"] == "https://www.pinterest.com/pin/%s/" % published["pinterest"]["result"]
    assert all(p["url"] is None for p in posts(client) if p["state"] != "published")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_network_that_is_busy_or_down_is_not_said_to_refuse_the_details(client, networks, status):
    networks.token_status = status
    try:
        answer = connect(client, "pinterest", board_id="b2", client_id="id", client_secret="secret", refresh_token="r-9")
    finally:
        networks.token_status = None
    assert answer.status_code == 424 and answer.json()["detail"] == "The network could not be reached. Try again in a moment."
    assert connect(client, "pinterest", board_id="b2", client_id="id", client_secret="wrong", refresh_token="r-9").status_code == 422


def test_the_new_refresh_token_is_kept_when_the_pin_is_refused(client, networks):
    assert connect(client, "pinterest", board_id="b3", client_id="id", client_secret="secret", refresh_token="first").status_code == 201
    pins = next(a["id"] for a in client("get", "/api/social").json()["accounts"] if a["account"] == "b3")
    handed_out = networks._tokens
    body = {"account_id": pins, "title": "t", "image_url": "https://cdn.example.com/c.png"}
    networks.refuse_pins = True
    try:
        for text in ("refused first", "refused second"):
            assert client("post", "/api/social/posts", json={**body, "text": text}).status_code == 202
        client.turn()
    finally:
        networks.refuse_pins = False
    assert networks.refresh_tokens_seen[-2:] == ["r-%d" % handed_out, "r-%d" % (handed_out + 1)], "each exchange spends the token the last one gave"
    assert next(p for p in posts(client) if p["text"] == "refused first")["detail"] == "Pinterest refused it (error 403): check the account's access, or connect it again"


def theirs(client, handle):
    """An account of the second tenant, which the tests above leave empty."""
    assert client("post", "/api/social/accounts", role="other", json={"network": "bluesky", "fields": {"handle": handle, "app_password": "app-pass"}}).status_code == 201
    return next(a["id"] for a in client("get", "/api/social", role="other").json()["accounts"] if a["account"] == handle)


def queue(client, role="other", **body):
    return client("post", "/api/social/posts", role=role, json=body)


def listed(client, **params):
    return client("get", "/api/social", role="other", params=params).json()


def ahead(**span):
    return (datetime.now(timezone.utc).replace(microsecond=0) + timedelta(**span)).isoformat()


def test_every_waiting_post_is_listed_soonest_first_and_the_older_ones_are_reached(client, world):
    account_id = theirs(client, "month.bsky.social")
    for n in range(56, 0, -1):
        assert queue(client, account_id=account_id, text="day %d" % n, publish_at=ahead(hours=12 * n)).status_code == 202
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("insert into social_post (tenant_id, account_id, text, state, publish_at) select %s, %s, 'past ' || n, "
                     "case when n = 60 then 'failed' else 'published' end, now() - make_interval(days => n) from generate_series(1, 60) n",
                     (world["tenants"]["other"], account_id))
    first = listed(client)
    waiting = [p["text"] for p in first["posts"] if p["state"] == "queued"]
    assert waiting == ["day %d" % n for n in range(1, 57)]
    past = [p["text"] for p in first["posts"] if p["state"] != "queued"]
    assert past == ["past %d" % n for n in range(1, 51)] and first["older"] is True
    more = listed(client, past=100)
    assert [p["text"] for p in more["posts"] if p["state"] != "queued"][-1] == "past 60" and more["older"] is False
    assert client("get", "/api/social", role="other", params={"past": 0}).status_code == 422


def test_a_waiting_post_is_read_in_full_and_changed_until_it_has_gone(client, world, networks):
    account_id = theirs(client, "edit.bsky.social")
    picture, when = networks.url + "/img/small.png", ahead(days=3)
    body = {"account_id": account_id, "text": "Opne late", "title": "The shop front", "image_url": picture, "link": "https://example.com/a", "publish_at": when}
    post_id = queue(client, **body).json()["id"]
    one = lambda: next(p for p in listed(client)["posts"] if p["id"] == post_id)
    shown = one()
    assert {k: shown[k] for k in ("account_id", "text", "title", "image_url", "link")} == {k: body[k] for k in ("account_id", "text", "title", "image_url", "link")}

    change = lambda role="other", **over: client("post", "/api/social/posts/%s" % post_id, role=role, json={**body, "publish_at": shown["publish_at"], **over})
    assert change(text="Open late").status_code == 200
    assert (one()["text"], one()["publish_at"], one()["state"]) == ("Open late", shown["publish_at"], "queued")
    assert change(publish_at=ahead(days=-1)).status_code == 422
    assert change(text="x" * 301).status_code == 422
    assert change(role="viewer").status_code == 403
    assert change(role="admin").status_code == 409, "another account's key cannot reach it"
    assert change(account_id=str(uuid.uuid4())).status_code == 404
    assert one()["text"] == "Open late"

    before = len(networks.bluesky_records)
    assert change(text="Open late tonight", publish_at=None).status_code == 200
    client.turn()
    assert [r["text"] for r in networks.bluesky_records[before:]] == ["Open late tonight https://example.com/a"]
    gone = change(text="too late")
    assert gone.status_code == 409 and gone.json()["detail"] == "Only a post that is still waiting can be changed."


def test_a_picture_too_large_or_not_answering_is_refused_when_post_is_pressed(client, networks, monkeypatch):
    account_id = theirs(client, "pictures.bsky.social")
    count = lambda: len(listed(client)["posts"])
    before = count()
    refusals = {
        networks.url + "/img/big.png": "The image is over 1,000,000 bytes.",
        networks.url + "/img/missing.png": "The image address did not answer with an image.",
        "http://127.0.0.1:9/a.png": "The image address did not answer.",
        "http://[::1": "The image address did not answer.",
    }
    for address, words in refusals.items():
        answer = queue(client, account_id=account_id, text="campaign day", image_url=address, publish_at=ahead(days=5))
        assert (answer.status_code, answer.json()["detail"]) == (422, words), address
    assert count() == before
    post_id = queue(client, account_id=account_id, text="kept", image_url=networks.url + "/img/small.png", publish_at=ahead(days=5)).json()["id"]
    changed = client("post", "/api/social/posts/%s" % post_id, role="other", json={"account_id": account_id, "text": "kept", "image_url": networks.url + "/img/big.png"})
    assert changed.status_code == 422
    assert next(p for p in listed(client)["posts"] if p["id"] == post_id)["image_url"].endswith("small.png")

    monkeypatch.delenv("ALLOW_PRIVATE_CONNECTOR_HOSTS")
    plain = queue(client, account_id=account_id, text="x", image_url="http://example.com/a.png")
    assert (plain.status_code, plain.json()["detail"]) == (422, "The image address must be a plain https address.")


def test_an_address_that_stops_answering_at_the_time_is_tried_again_and_named_in_the_reason(client, networks):
    account_id = theirs(client, "gone.bsky.social")
    address = networks.url + "/img/small.png"
    post_id = queue(client, account_id=account_id, text="sale day", image_url=address, publish_at=ahead(days=4)).json()["id"]
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("update social_post set publish_at = now() where id = %s", (post_id,))
    networks.images_down = True
    try:
        client.turn()
    finally:
        networks.images_down = False
    failed = next(p for p in listed(client)["posts"] if p["id"] == post_id)
    assert (failed["state"], failed["detail"], failed["image_url"]) == ("queued", "the image address did not answer; it is tried again in a few minutes", address)
    with psycopg.connect(DSN, autocommit=True) as conn:  # the picture never came back inside the time a post is retried for
        conn.execute("update social_post set publish_at = now() - interval '2 days', claimed_at = null where id = %s", (post_id,))
    networks.images_down = True
    try:
        client.turn()
    finally:
        networks.images_down = False
    ended = next(p for p in listed(client)["posts"] if p["id"] == post_id)
    assert (ended["state"], ended["detail"]) == ("failed", "the image address did not answer")


def test_an_account_with_nothing_to_sign_in_with_is_said_so_and_takes_no_post(client, world):
    with psycopg.connect(DSN, autocommit=True) as conn:
        account_id = str(conn.execute("insert into social_account (tenant_id, network, account) values (%s, 'bluesky', 'sample.invalid') returning id",
                                      (world["tenants"]["other"],)).fetchone()[0])
    accounts = {a["account"]: a["connected"] for a in listed(client)["accounts"]}
    assert accounts["sample.invalid"] is False and accounts["month.bsky.social"] is True
    refused = queue(client, account_id=account_id, text="hello")
    assert (refused.status_code, refused.json()["detail"]) == (409, "Connect that account again before posting to it.")
    assert not any(p["account"] == "sample.invalid" for p in listed(client)["posts"])


def test_the_same_key_queues_a_post_once(client, networks):
    """The answer to Post was lost: pressed again it says the post is already there, and only one goes out."""
    assert connect(client, "bluesky", handle="shop.bsky.social", app_password="app-pass").status_code == 201
    body = {"account_id": account(client, "bluesky"), "text": "pressed twice", "key": "web-twice-1"}
    first, again = client("post", "/api/social/posts", json=body), client("post", "/api/social/posts", json=body)
    assert first.status_code == 202 and again.status_code == 202
    assert again.json()["id"] == first.json()["id"] and again.json()["already"] is True and "already" not in first.json()
    client.turn()
    assert [p["text"] for p in posts(client)].count("pressed twice") == 1
    assert [r["text"] for r in networks.bluesky_records].count("pressed twice") == 1


def test_the_same_press_sends_a_post_that_never_went_out(client, networks):
    """Failed or cancelled means nothing is on the network, so saying "already queued" would lose the post."""
    body = {"account_id": account(client, "bluesky"), "text": "second chance", "key": "web-again-1",
            "publish_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
    first = client("post", "/api/social/posts", json=body).json()
    assert client("post", "/api/social/posts/%s/cancel" % first["id"]).status_code == 200
    again = client("post", "/api/social/posts", json=body).json()
    assert again["id"] != first["id"] and again["state"] == "queued" and "already" not in again
    assert client("post", "/api/social/posts", json=body).json() == {"id": again["id"], "state": "queued", "already": True}
    client("post", "/api/social/posts/%s/cancel" % again["id"])


@pytest.mark.parametrize("typed, kept", [
    ("www.example.com/new-roast", "https://www.example.com/new-roast"), ("  example.com ", "https://example.com"), ("HTTP://example.com/a", "HTTP://example.com/a"),
    ("example.com:8443/a", "https://example.com:8443/a"), ("", ""),
])
def test_a_link_typed_without_its_scheme_is_given_one(typed, kept):
    assert social_api._web_address(typed) == kept


@pytest.mark.parametrize("typed", ["new-roast", "not a link.com", "mailto:hello@example.com", "javascript:alert(1)", "ftp://example.com/a", "https://[bad", "https://localhost"])
def test_what_is_no_web_address_is_refused(typed):
    with pytest.raises(social_api.HTTPException) as refused:
        social_api._web_address(typed)
    assert refused.value.status_code == 422 and "link is a web address" in refused.value.detail


@pytest.mark.parametrize("typed, kept", [("@Demo-store.invalid", "demo-store.invalid"), ("demo-store.invalid", "demo-store.invalid"), ("did:plc:AbC", "did:plc:AbC")])
def test_a_handle_has_one_spelling(typed, kept):
    assert social_api._handle(typed) == kept


def test_a_restart_in_the_middle_of_publishing_leaves_the_posts_not_yet_tried_still_queued(client, networks, monkeypatch):
    bsky = account(client, "bluesky")
    soon = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    for n in range(3):
        assert client("post", "/api/social/posts", json={"account_id": bsky, "text": "batch %d" % n, "publish_at": soon}).status_code == 202
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("update social_post set publish_at = now() - interval '1 minute' where text like 'batch %'")

    class Killed(BaseException):
        pass

    def die(*args):
        raise Killed

    monkeypatch.setattr(service, "_send_bluesky", die)
    with pytest.raises(Killed):
        client.publish()
    states = sorted(p["state"] for p in posts(client) if p["text"].startswith("batch "))
    assert states == ["queued", "queued", "sending"]
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("update social_post set state = 'cancelled' where text like 'batch %'")


def test_a_sign_in_the_network_has_ended_is_said_on_the_account_until_it_is_connected_again(client, networks):
    def listed(network):
        return next(a for a in client("get", "/api/social").json()["accounts"] if a["network"] == network)

    assert connect(client, "bluesky", handle="shop.bsky.social", app_password="app-pass").status_code == 201
    assert connect(client, "pinterest", board_id="b1", client_id="id", client_secret="secret", refresh_token="r-9").status_code == 201
    pin = {"account_id": account(client, "pinterest"), "title": "Winter", "image_url": "https://cdn.example.com/w.png"}
    note = {"account_id": account(client, "bluesky")}

    def sent(text, body):
        assert client("post", "/api/social/posts", json={**body, "text": text}).status_code == 202
        client.turn()
        found = next(p for p in posts(client) if p["text"] == text)
        return found["state"], found["detail"]

    # a network that is only busy or down says nothing about the sign-in
    networks.token_status = 503
    assert sent("winter busy", pin) == ("queued", "Pinterest had a problem (error 503); it is tried again in a few minutes")
    _run("update social_post set state = 'cancelled' where text = 'winter busy'")
    networks.token_status = None
    assert listed("pinterest")["problem"] == ""

    for status in (400, 401, 403):
        networks.token_status = status
        assert sent("winter %d" % status, pin) == ("failed", "Pinterest no longer accepts this sign-in: connect the account again")
        assert listed("pinterest")["problem"] == "Pinterest no longer accepts this sign-in: connect the account again"
        networks.token_status = None
        assert connect(client, "pinterest", board_id="b1", client_id="id", client_secret="secret", refresh_token="r-%d" % status).status_code == 201
        assert listed("pinterest")["problem"] == ""

    # Bluesky: the app password was taken back after the account was connected
    networks.app_password = "another"
    try:
        assert sent("winter note", note) == ("failed", "Bluesky no longer accepts this sign-in: connect the account again")
        assert listed("bluesky")["problem"] == "Bluesky no longer accepts this sign-in: connect the account again"
    finally:
        networks.app_password = "app-pass"
    # a post that gets through shows the sign-in works again
    assert sent("winter back", note)[0] == "published"
    assert listed("bluesky")["problem"] == ""


def test_a_pinterest_sign_in_that_does_not_answer_holds_no_database_connection(client, world, networks):
    assert connect(client, "pinterest", board_id="b9", client_id="id", client_secret="secret", refresh_token="r-held").status_code == 201
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    body = {"account_id": account(client, "pinterest"), "title": "Held", "image_url": "https://cdn.example.com/h.png", "publish_at": later}
    assert client("post", "/api/social/posts", json=body).status_code == 202
    with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("select set_config('app.tenant_id', %s, false)", (world["tenants"]["posts"],))
        cur.execute("update social_post set publish_at = now() where state = 'queued' and title = 'Held'")
    asked, networks.token_gate = networks.token_asked, threading.Event()
    pool = client.worker().pool

    async def run():
        publishing = asyncio.ensure_future(service.publish_due(client.worker()))
        try:
            for _ in range(200):
                if networks.token_asked > asked:
                    break
                await asyncio.sleep(0.05)
            assert networks.token_asked > asked
            assert pool.get_size() - pool.get_idle_size() == 0, "a connection is held while the network does not answer"
        finally:
            networks.token_gate.set()
            await publishing

    try:
        client.loop.run_until_complete(run())
    finally:
        networks.token_gate = None
    assert next(p for p in posts(client) if p["title"] == "Held")["state"] == "published"


@pytest.mark.parametrize("own_clock", [True, False], ids=["the server's own clock", "the timer route"])
def test_a_post_goes_at_its_time_while_the_syncs_and_flows_still_wait_on_a_vendor(client, networks, monkeypatch, own_clock):
    from fastapi import FastAPI

    from app.api import main

    handle, text, started = "held%d.bsky.social" % own_clock, "on its minute %d" % own_clock, []
    assert connect(client, "bluesky", handle=handle, app_password="app-pass").status_code == 201
    bsky = next(a["id"] for a in client("get", "/api/social").json()["accounts"] if a["account"] == handle)

    async def stuck(*_):
        started.append(1)
        await asyncio.sleep(3600)

    monkeypatch.setattr(main, "run_all", stuck)
    monkeypatch.setattr(main, "CLOCK_SECONDS", 0.05)
    monkeypatch.setenv("SYNC_CLOCK", "1" if own_clock else "0")
    soon = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
    assert client("post", "/api/social/posts", json={"account_id": bsky, "text": text, "publish_at": soon}).status_code == 202

    def sent():
        return text in [r["text"] for r in networks.bluesky_records]

    async def drive():
        app = FastAPI()
        async with main.lifespan(app):
            await asyncio.sleep(1.2)
            turn = None if own_clock else asyncio.ensure_future(app.state.run_due())
            try:
                for _ in range(100):
                    if sent():
                        break
                    await asyncio.sleep(0.05)
                assert started and sent(), "the post waits behind the syncs and the flows"
            finally:
                if turn:
                    turn.cancel()

    client.loop.run_until_complete(drive())


def test_a_save_that_another_beat_while_the_picture_was_looked_at_is_refused(client, world, networks, monkeypatch):
    from app.api import social

    account_id = theirs(client, "race.bsky.social")
    body = {"account_id": account_id, "text": "Friday", "title": "", "image_url": "", "link": "", "publish_at": ahead(days=3)}
    post_id = queue(client, **body).json()["id"]
    looked = social._sendable

    async def meanwhile(request, tenant_id, given):
        await looked(request, tenant_id, given)
        async with request.app.state.db.tenant(tenant_id) as conn:
            await conn.execute("update social_post set text = 'Saturday' where id = $1::uuid", post_id)

    monkeypatch.setattr(social, "_sendable", meanwhile)
    stale = client("post", "/api/social/posts/%s" % post_id, role="other", json={**body, "text": "Friday, again"})
    assert stale.status_code == 409 and "changed since you saw it" in stale.json()["detail"], stale.text
    assert next(p for p in listed(client)["posts"] if p["id"] == post_id)["text"] == "Saturday"
    client("post", "/api/social/posts/%s/cancel" % post_id)


def days_on(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()


def test_a_cancel_from_a_screen_that_shows_the_old_words_is_refused(client, networks):
    mine = account(client, "bluesky")
    made = client("post", "/api/social/posts", json={"account_id": mine, "text": "cancel me", "publish_at": days_on(3)}).json()
    shown = next(p for p in posts(client) if p["id"] == made["id"])
    drawn = {name: shown[name] for name in ("account_id", "text", "title", "image_url", "link", "publish_at")}
    assert client("post", "/api/social/posts/%s" % made["id"], json={**drawn, "text": "moved, keep this", "publish_at": days_on(30)}).status_code == 200
    refused = client("post", "/api/social/posts/%s/cancel" % made["id"], json={"seen": drawn})
    assert refused.status_code == 409 and "changed since you saw it" in refused.json()["detail"], refused.text
    now = next(p for p in posts(client) if p["id"] == made["id"])
    assert now["state"] == "queued"
    assert client("post", "/api/social/posts/%s/cancel" % made["id"], json={"seen": {name: now[name] for name in drawn}}).status_code == 200


def test_a_post_that_did_not_go_out_is_posted_again_once(client, networks):
    mine = account(client, "bluesky")
    first = client("post", "/api/social/posts", json={"account_id": mine, "text": "again once", "publish_at": days_on(5)}).json()["id"]
    assert client("post", "/api/social/posts", json={"account_id": mine, "text": "x", "replaces": first}).status_code == 409, "it is still waiting"
    assert client("post", "/api/social/posts", json={"account_id": mine, "text": "x", "replaces": str(uuid.uuid4())}).status_code == 404
    _run("update social_post set state = 'failed' where id = '%s'" % first)
    assert next(p for p in posts(client) if p["id"] == first)["posted_again"] is False
    later = {"account_id": mine, "text": "again once", "publish_at": days_on(8), "replaces": first}
    one = client("post", "/api/social/posts", json={**later, "key": "tab-one"}).json()
    two = client("post", "/api/social/posts", json={**later, "key": "tab-two"}).json()
    assert two["already"] is True and two["id"] == one["id"] and two["state"] == "queued"
    assert [p["text"] for p in posts(client)].count("again once") == 2, "the failed one and its one replacement"
    assert next(p for p in posts(client) if p["id"] == first)["posted_again"] is True
