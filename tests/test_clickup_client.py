"""The ClickUp client and webhook receiver against the stand-in server in app/connectors/clickup_fake.py (written from docs/vendor-contract/clickup).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * the personal token is sent as it is, with no Bearer word, and a wrong one is an AuthError that is never retried;
  * a 429 waits until the Unix time in X-RateLimit-Reset, computed against an injected clock, and a wait past the cap is handed back without sleeping;
  * a create is never resent after a 5xx or a lost answer, and `ensure_task` finds a task by its tag first, so a repeat never makes a second task;
  * a listing is paged from page 0 and a short page ends it; a listing that never ends is stopped;
  * a webhook delivery is verified over the RAW bytes with the hex SHA-256 HMAC, one history item is handled once by `{webhook_id}:{history_item_id}`, and a failing handler is answered 500.
"""
from __future__ import annotations

import json
import random
import sys
import threading
import urllib.request
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.clickup_fake import TOKEN, FakeClickUp  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.orchestration.clickup import MAX_PAGES, ClickUpClient, ClickUpWebhookReceiver, idempotency_key, sign, verify_signature  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402

T0 = 1_800_000_000.0


def make(server: FakeClickUp, **kw):
    slept: list[float] = []
    client = ClickUpClient(kw.pop("token", TOKEN), server.url, sleep=slept.append, now=lambda: T0, **kw)
    return client, slept


def test_the_token_is_sent_as_it_is_and_a_bearer_word_is_refused():
    with FakeClickUp() as server:
        client, _ = make(server)
        assert client.me()["username"] == "Stand-in User"
        assert server.requests[0].headers["authorization"] == TOKEN
        bearer, slept = make(server, token="Bearer " + TOKEN)
        with pytest.raises(AuthError) as err:
            bearer.me()
        assert err.value.status == 401 and err.value.messages == ["Token invalid"] and slept == []


def test_create_update_comment_and_read_back():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, _ = make(server)
        task = client.create_task(lst, "Order A1 shipped", description="d", priority=3, tags=["order-A1"])
        assert task["name"] == "Order A1 shipped" and task["tags"] == [{"name": "order-A1"}]
        client.update_task(task["id"], status="complete")
        client.add_comment(task["id"], "Delivered")
        assert server.tasks[task["id"]]["status"] == {"status": "complete"}
        assert [c["text"] for c in server.comments[task["id"]]] == ["Delivered"]
        sent = [r for r in server.requests if r.method == "POST" and r.path == "/list/901/task"][0]
        assert json.loads(sent.body)["notify_all"] is False
        with pytest.raises(ValueError):
            client.create_task(lst, "")
        with pytest.raises(ValueError):
            client.update_task(task["id"])
        with pytest.raises(ValueError):
            client.add_comment(task["id"], "")


def test_a_bad_request_carries_the_vendors_err_and_is_not_retried():
    with FakeClickUp() as server:
        client, slept = make(server)
        with pytest.raises(ApiError) as err:
            client.create_task("nope", "x")
        assert err.value.status == 404 and err.value.messages == ["List ID invalid"] and slept == [] and len(server.requests) == 1


def test_a_429_waits_until_the_reset_the_vendor_names():
    with FakeClickUp(quota=1, window=10.0, clock=lambda: T0) as server:
        client, slept = make(server)
        client.me()
        client._max_retries = 1
        with pytest.raises(RateLimitedError):  # still inside the window after the wait, because the stand-in clock does not move
            client.me()
        # reset = int(T0 + 10) + 1, so the wait is that moment minus the client's own now
        assert slept == [11.0] and server.requests[1].headers["authorization"] == TOKEN


def test_a_wait_longer_than_the_cap_is_handed_back_and_never_slept():
    with FakeClickUp(quota=1, window=500.0, clock=lambda: T0) as server:
        client, slept = make(server, max_wait=60.0)
        client.me()
        with pytest.raises(RateLimitedError) as err:
            client.me()
        assert err.value.retry_after == 501.0 and slept == []


def test_a_5xx_never_resends_a_create_and_the_task_made_before_a_lost_answer_is_found_by_its_tag():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, slept = make(server)
        server.faults.append(Fault(503, {"err": "down", "ECODE": "APP_003"}))
        with pytest.raises(OutcomeUnknown):
            client.create_task(lst, "x")
        assert len(server.requests) == 1 and slept == [] and server.tasks == {}
        server.lose_answers = 1
        with pytest.raises(OutcomeUnknown):
            client.ensure_task(lst, "order-A1", "Order A1")
        task, created = client.ensure_task(lst, "order-A1", "Order A1")
        assert created is False and len(server.tasks) == 1 and task["name"] == "Order A1"


def test_ensure_task_makes_one_task_per_tag_and_keeps_the_caller_tags():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, _ = make(server)
        a, created_a = client.ensure_task(lst, "order-A1", "Order A1", tags=["shipping"])
        b, created_b = client.ensure_task(lst, "order-A1", "Order A1 again")
        c, created_c = client.ensure_task(lst, "order-A2", "Order A2")
        assert (created_a, created_b, created_c) == (True, False, True) and a["id"] == b["id"] != c["id"]
        assert {t["name"] for t in server.tasks[a["id"]]["tags"]} == {"shipping", "order-A1"}


def test_a_closed_task_is_still_found_by_its_tag():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, _ = make(server)
        task, _ = client.ensure_task(lst, "order-A1", "Order A1")
        client.update_task(task["id"], status="complete")
        again, created = client.ensure_task(lst, "order-A1", "Order A1")
        assert created is False and again["id"] == task["id"]


def test_a_listing_is_paged_from_zero_and_a_short_page_ends_it():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, _ = make(server)
        for i in range(250):
            client.create_task(lst, "t%d" % i, tags=["bulk"])
        server.requests.clear()
        tasks = list(client.iter_tasks(lst, tags=["bulk"]))
        pages = [r.query["page"] for r in server.requests]
        assert len(tasks) == 250 and pages == ["0", "1", "2"]


def test_a_listing_that_never_ends_is_stopped():
    def full_page(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"tasks": [{"id": str(i)} for i in range(100)]})

    client = ClickUpClient(TOKEN, "http://stand-in.invalid/api/v2", transport=httpx.MockTransport(full_page), sleep=lambda s: None)
    with pytest.raises(ApiError) as err:
        list(client.iter_tasks("901"))
    assert "never ended" in err.value.messages[0] and MAX_PAGES == 50


# -- the webhook

BODY = b'{"webhook_id":"7689a169","event":"taskStatusUpdated","task_id":"c0j","history_items":[{"id":"h1"},{"id":"h2"}]}'


def test_a_signature_is_the_hex_sha256_hmac_of_the_raw_bytes():
    secret = "stand-in-secret"
    good = sign(secret, BODY)
    assert len(good) == 64 and verify_signature(secret, BODY, good) and verify_signature(secret, BODY, good.upper())
    assert not verify_signature(secret, BODY, None) and not verify_signature(secret, BODY, "") and not verify_signature("other", BODY, good)
    assert not verify_signature(secret, BODY + b" ", good)
    spaced = json.dumps(json.loads(BODY)).encode()  # a re-serialised body differs by spaces and must not verify
    assert spaced != BODY and not verify_signature(secret, spaced, good)


def test_the_idempotency_key_is_the_webhook_id_and_each_history_item_id():
    assert idempotency_key(json.loads(BODY)) == ["7689a169:h1", "7689a169:h2"]
    fallback = idempotency_key({"webhook_id": "w", "event": "listUpdated"})
    assert len(fallback) == 1 and fallback[0].startswith("w:") and fallback == idempotency_key({"webhook_id": "w", "event": "listUpdated"})


def _receive(handler, secret="stand-in-secret"):
    return ClickUpWebhookReceiver("h1", secret, handler)


def test_the_receiver_refuses_a_forged_a_missing_and_a_malformed_delivery_and_reads_nothing_of_them():
    seen: list[dict] = []
    rx = _receive(seen.append)
    assert rx.handle("h1", {"X-Signature": "0" * 64}, BODY).status == 401
    assert rx.handle("h1", {}, BODY).status == 401
    garbage = b"not json"
    assert rx.handle("h1", {"X-Signature": sign("stand-in-secret", garbage)}, garbage).status == 400
    assert rx.handle("other", {"X-Signature": sign("stand-in-secret", BODY)}, BODY).status == 404
    assert rx.handle("h1", {"X-Signature": sign("stand-in-secret", b"x" * (1024 * 1024 + 1))}, b"x" * (1024 * 1024 + 1)).status == 413
    assert seen == [] and rx.refused == ["bad_signature", "bad_signature", "malformed", "unknown_hook", "too_large"]


def test_a_history_item_is_handled_once_and_a_failing_handler_is_answered_500_until_it_works():
    calls: list[str] = []
    state = {"fail": 2}

    def handler(event):
        calls.append(event["event"])
        if state["fail"]:
            state["fail"] -= 1
            raise RuntimeError("downstream down")

    rx = _receive(handler)
    headers = {"X-Signature": sign("stand-in-secret", BODY)}
    assert [rx.handle("h1", headers, BODY).status for _ in range(3)] == [500, 500, 200]
    assert rx.handle("h1", headers, BODY).status == 200
    assert calls == ["taskStatusUpdated"] * 3  # the fourth delivery was a repeat of a handled item
    other = json.dumps({"webhook_id": "7689a169", "event": "taskStatusUpdated", "history_items": [{"id": "h2"}, {"id": "h3"}]}).encode()
    assert rx.handle("h1", {"X-Signature": sign("stand-in-secret", other)}, other).status == 200 and len(calls) == 4


def test_a_real_webhook_is_created_signed_delivered_over_http_and_handled_once():
    with FakeClickUp() as server:
        lst = server.add_list("901")
        client, _ = make(server)
        got: list[dict] = []
        hooks: dict[str, ClickUpWebhookReceiver] = {}

        class Door:
            def handle(self, hook_id, headers, body):
                return hooks["rx"].handle(hook_id, headers, body)

        http_server = serve(Door(), "127.0.0.1", 0, prefix="clickup")
        threading.Thread(target=http_server.serve_forever, daemon=True).start()
        try:
            endpoint = "http://127.0.0.1:%d/hooks/clickup/h1" % http_server.server_address[1]
            hook = client.create_webhook("T1", endpoint, ["taskStatusUpdated"], list_id=lst)
            hooks["rx"] = ClickUpWebhookReceiver("h1", hook["webhook"]["secret"], got.append)
            items = [{"id": "hist-1", "after": "complete"}]
            assert server.deliver(hook["id"], "taskStatusUpdated", items, task_id="c0j") == 200
            assert server.deliver(hook["id"], "taskStatusUpdated", items, task_id="c0j") == 200
            assert server.deliver(hook["id"], "taskStatusUpdated", [{"id": "hist-2"}], task_id="c0j", secret="wrong") == 401
            assert len(got) == 1 and got[0]["task_id"] == "c0j"
        finally:
            http_server.shutdown()
            http_server.server_close()


def test_seeded_random_worlds_make_one_task_per_tag_whatever_faults_hit():
    for seed in range(30):
        rng = random.Random(seed)
        with FakeClickUp() as server:
            lst = server.add_list("901")
            client, _ = make(server, max_retries=3)
            tags = ["order-%d" % i for i in range(4)]
            for _ in range(rng.randint(8, 24)):
                roll = rng.random()
                if roll < 0.25:
                    server.faults.append(Fault(rng.choice([500, 503]), {"err": "down", "ECODE": "APP_003"}))
                elif roll < 0.4:
                    server.lose_answers += 1
                elif roll < 0.45:
                    server.faults.append(Fault(0, drop=True))
                tag = rng.choice(tags)
                for _attempt in range(4):  # a caller that retries after OutcomeUnknown, as the flow does
                    try:
                        client.ensure_task(lst, tag, "Task " + tag)
                        break
                    except (OutcomeUnknown, ApiError):
                        continue
            by_tag: dict[str, int] = {}
            for task in server.tasks.values():
                for t in task["tags"]:
                    by_tag[t["name"]] = by_tag.get(t["name"], 0) + 1
            assert all(n == 1 for n in by_tag.values()), "a tag has two tasks (seed %d): %s" % (seed, by_tag)
