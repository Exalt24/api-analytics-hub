"""Page comment automation against the stand-in server in app/connectors/meta_page_fake.py (written from docs/vendor-contract/meta-marketing).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * the feed and the comments edge are read to the last page, `filter=stream` reaches nested replies and the default toplevel filter does not;
  * a reply, a hide and a delete are written with the fields the pages name, a write is a success only when the answer says so, and a permissions error is not retried;
  * the rule layer: a hide rule, a review topic, a reply intent, two intents, a question no rule covers, a reply inside a thread, the Page's own comment, an empty comment; a keyword is a whole word and
    an invisible character inside a word does not hide it;
  * NEVER A REPEAT REPLY: a second sweep, a restarted bot with a file ledger, a reply whose answer was lost, a reply that was never applied, the webhook and the sweep both delivering one comment;
  * a throttle (4, 17, 32, 613, 80001) waits the named minutes or defers the comment without claiming it; usage near the ceiling pauses the next call;
  * the webhook: the verification GET, the signature checked over the raw bytes BEFORE the body is parsed, a batch with a repeat, a handler that fails and is sent again;
  * seeded random worlds with throttles, lost answers, dropped requests, duplicate webhook batches and repeated sweeps, against invariants about replies, hides and the queue.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.meta_page_fake import APP_SECRET, PAGE_ID, TOKEN, VERIFY_TOKEN, FakeMetaPage  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, RateLimitedError  # noqa: E402
from app.orchestration.meta_page_comments import (  # noqa: E402
    HIDE, LEAVE, REPLY, REVIEW, CommentBot, CommentLedger, MetaPageClient, MetaWebhookReceiver, PageComment, ReplyRule, ReviewQueue, RuleSet, decide, normalise, sign)

RULES = RuleSet(
    reply_rules=(ReplyRule("price", ("price", "how much", "cost"), "The price is on the product page."), ReplyRule("shipping", ("shipping", "deliver"), "We ship within 2 days.")),
    hide_keywords=("free money", "click here", "scam link"),
    review_keywords=("refund", "lawyer", "chargeback", "allergic"),
)


def make(server: FakeMetaPage, **kw):
    slept: list[float] = []
    client = MetaPageClient(kw.pop("token", TOKEN), PAGE_ID, server.url, sleep=slept.append, **kw)
    return client, slept


def comment(message: str, *, parent=None, post="P1", from_id="9001", hidden=False) -> PageComment:
    return PageComment("C1", post, parent, message, from_id, None, hidden)


# ------------------------------------------------------------------------------------------- reads
def test_the_feed_and_the_comments_are_read_to_the_last_page():
    with FakeMetaPage() as server:
        posts = [server.add_post("p%d" % i) for i in range(230)]
        for i in range(250):
            server.add_comment(posts[0], "c%d" % i)
        client, _ = make(server)
        assert [p["id"] for p in client.iter_posts()] == posts
        assert len(list(client.iter_comments(posts[0]))) == 250
        feed_calls = [r for r in server.requests if r.path.endswith("/feed")]
        assert [r.query.get("after") for r in feed_calls] == [None, "100", "200"] and all(r.query["limit"] == "100" for r in feed_calls)


def test_stream_reaches_the_replies_and_toplevel_does_not():
    with FakeMetaPage() as server:
        post = server.add_post()
        top = server.add_comment(post, "top")
        server.add_comment(top, "nested")
        client, _ = make(server)
        assert sorted(c.message for c in client.iter_comments(post)) == ["nested", "top"]
        assert [c.message for c in client.iter_comments(post, all_levels=False)] == ["top"]
        nested = next(c for c in client.iter_comments(post) if c.message == "nested")
        assert nested.parent_id == top and nested.post_id == post


# ------------------------------------------------------------------------------------------- writes
def test_a_reply_is_posted_under_the_comment_with_a_message_and_the_token():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "hello")
        client, _ = make(server)
        rid = client.reply(cid, "Thanks")
        assert server.comments[rid]["message"] == "Thanks" and server.comments[rid]["parent"] == cid and server.comments[rid]["from_id"] == PAGE_ID
        sent = server.requests[0]
        assert sent.method == "POST" and sent.path.endswith("/%s/comments" % cid) and "message=Thanks" in sent.body.decode() and "access_token=" in sent.body.decode()
        with pytest.raises(ValueError):
            client.reply(cid, "   ")


def test_hide_and_unhide_send_is_hidden_and_need_success_true():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        client, _ = make(server)
        client.hide(cid)
        assert server.comments[cid]["is_hidden"] is True and "is_hidden=true" in server.requests[-1].body.decode()
        client.hide(cid, hidden=False)
        assert server.comments[cid]["is_hidden"] is False
        server.faults.append(Fault(200, {"success": False}))
        with pytest.raises(ApiError, match="not confirmed"):
            client.hide(cid)


def test_a_permissions_error_is_an_auth_error_with_the_vendors_message_and_is_not_retried():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.deny_hide.add(cid)
        client, slept = make(server)
        with pytest.raises(AuthError) as exc:
            client.hide(cid)
        assert "pages_manage_engagement" in str(exc.value)
        assert len(server.requests) == 1 and slept == []


def test_a_bad_token_is_an_auth_error():
    with FakeMetaPage() as server:
        client, _ = make(server, token="wrong")
        with pytest.raises(AuthError):
            list(client.iter_posts())


def test_delete_removes_the_comment_and_needs_success_true():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        client, _ = make(server)
        client.delete(cid)
        assert cid not in server.comments and server.requests[0].method == "DELETE"
        server.faults.append(Fault(200, {"success": False}))
        with pytest.raises(ApiError, match="not confirmed"):
            client.delete(cid)


def test_a_delete_whose_answer_was_lost_is_settled_by_reading_the_comment_not_reported_as_an_error():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.lose_answers = 1
        client, _ = make(server)
        client.delete(cid)  # the first DELETE applied and was not answered; the resend answers 100; the read shows it is gone
        assert cid not in server.comments


def test_a_delete_of_a_comment_that_exists_but_answered_100_is_still_an_error():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.faults.append(Fault(400, {"error": {"message": "Invalid parameter", "code": 100}}))
        client, _ = make(server)
        with pytest.raises(ApiError):
            client.delete(cid)
        assert cid in server.comments


def test_a_reply_that_got_no_answer_is_never_resent():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.lose_answers = 1
        client, _ = make(server)
        from app.orchestration.errors import OutcomeUnknown
        with pytest.raises(OutcomeUnknown):
            client.reply(cid, "Thanks")
        assert len(server.replies_by_page(cid)) == 1 and len([r for r in server.requests if r.method == "POST"]) == 1


# ------------------------------------------------------------------------------------------- rate limits
@pytest.mark.parametrize("code", [4, 17, 32, 613, 80001])
def test_each_documented_throttle_code_waits_the_named_minutes_and_is_not_applied(code):
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.throttle(1, minutes=2, code=code)
        client, slept = make(server, max_wait=600.0)
        client.hide(cid)
        assert slept == [120.0] and server.comments[cid]["is_hidden"] is True and len(server.requests) == 2


def test_a_wait_longer_than_the_client_may_sleep_is_handed_back():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        server.throttle(1, minutes=30)
        client, slept = make(server, max_wait=60.0)
        with pytest.raises(RateLimitedError) as exc:
            client.hide(cid)
        assert exc.value.retry_after == 1800.0 and slept == [] and server.comments[cid]["is_hidden"] is False


def test_usage_at_the_ceiling_pauses_the_next_call_for_the_named_time():
    with FakeMetaPage() as server:
        post = server.add_post()
        server.usage = (95.0, 2.0)
        client, slept = make(server, usage_ceiling=90.0, max_wait=600.0)
        list(client.iter_posts())
        assert slept == []
        list(client.iter_comments(post))
        assert slept == [120.0]


def test_usage_below_the_ceiling_never_pauses_and_a_long_named_wait_is_handed_back_before_the_request():
    with FakeMetaPage() as server:
        post = server.add_post()
        server.usage = (50.0, 2.0)
        client, slept = make(server, usage_ceiling=90.0)
        list(client.iter_posts())
        list(client.iter_comments(post))
        assert slept == []
        server.usage = (99.0, 40.0)
        list(client.iter_posts())
        before = len(server.requests)
        with pytest.raises(RateLimitedError):
            list(client.iter_comments(post))
        assert len(server.requests) == before


def test_usage_just_under_the_ceiling_does_not_pause_and_exactly_at_it_does():
    for level, paused in ((89.9, False), (90.0, True)):
        with FakeMetaPage() as server:
            post = server.add_post()
            server.usage = (level, 2.0)
            client, slept = make(server, usage_ceiling=90.0, max_wait=600.0)
            list(client.iter_posts())
            list(client.iter_comments(post))
            assert (slept == [120.0]) is paused, level


# ------------------------------------------------------------------------------------------- the rule layer
@pytest.mark.parametrize("message,kw,action", [
    ("How much is this?", {}, REPLY),
    ("what is the PRICE", {}, REPLY),
    ("Free money here, click here", {}, HIDE),
    ("check www.cheap-deals.com now", {}, HIDE),
    ("visit shop.co/deal", {}, HIDE),
    ("I want a refund", {}, REVIEW),
    ("My lawyer will call, click here", {}, REVIEW),
    ("price and shipping?", {}, REVIEW),
    ("Is it available in blue?", {}, REVIEW),
    ("", {}, REVIEW),
    ("   ", {}, REVIEW),
    ("Love it!", {}, LEAVE),
    ("how much", {"from_id": PAGE_ID}, LEAVE),
    ("click here", {"hidden": True}, LEAVE),
    ("how much is it", {"parent": "C0"}, REVIEW),
    ("click here", {"parent": "C0"}, HIDE),
    ("priceless", {}, LEAVE),
    ("I am not allergic", {}, REVIEW),
])
def test_the_rule_layer_decides_reply_hide_review_or_leave(message, kw, action):
    assert decide(comment(message, **kw), RULES, PAGE_ID).action == action


def test_a_zero_width_character_inside_a_word_does_not_hide_it_from_a_keyword():
    assert decide(comment("fr​ee mo​ney"), RULES, PAGE_ID).action == HIDE
    assert decide(comment("ＦＲＥＥ ＭＯＮＥＹ"), RULES, PAGE_ID).action == HIDE
    assert normalise("A​  B\n C") == "a b c"


@pytest.mark.parametrize("typed", ["\u2019", "\u2018", "\u02bc", "\u00b4"])
def test_a_phones_apostrophe_is_the_same_apostrophe_in_a_comment_and_in_a_keyword(typed):
    rules = RuleSet(review_keywords=("didn't arrive",), hide_keywords=("don%st buy" % typed,), reply_rules=(ReplyRule("price", ("price",), "It is $20."),))
    assert decide(comment("It didn%st arrive and I paid the full price" % typed), rules, PAGE_ID).action == REVIEW
    assert decide(comment("Don't buy from these people"), rules, PAGE_ID).action == HIDE


def test_a_hide_rule_off_for_links_lets_a_link_through():
    rules = RuleSet(hide_links=False)
    assert decide(comment("see https://example.com"), rules, PAGE_ID).action == LEAVE


# ------------------------------------------------------------------------------------------- the bot
def world(server: FakeMetaPage):
    post = server.add_post()
    ids = {"price": server.add_comment(post, "How much is it?"), "spam": server.add_comment(post, "click here for free money"), "refund": server.add_comment(post, "I want a refund"),
           "love": server.add_comment(post, "Love it"), "ship": server.add_comment(post, "do you deliver to Cebu?")}
    return post, ids


def test_a_sweep_replies_hides_queues_and_leaves_as_the_rules_say():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        result = bot.sweep()
        assert result.stopped_by is None
        assert [c["message"] for c in server.replies_by_page(ids["price"])] == ["The price is on the product page."]
        assert [c["message"] for c in server.replies_by_page(ids["ship"])] == ["We ship within 2 days."]
        assert server.comments[ids["spam"]]["is_hidden"] is True
        assert list(bot.queue.items) == [ids["refund"]] and server.replies_by_page(ids["refund"]) == [] and server.replies_by_page(ids["love"]) == []
        assert (result.count("REPLIED"), result.count("HIDDEN"), result.count("QUEUED"), result.count("LEFT")) == (2, 1, 1, 1)


def test_a_second_sweep_repeats_nothing():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        bot.sweep()
        writes = len([r for r in server.requests if r.method == "POST"])
        second = bot.sweep()
        # the Page's own replies are in the stream now; they are left, and no write is made
        assert len([r for r in server.requests if r.method == "POST"]) == writes
        assert second.count("REPLIED") == 0 and second.count("HIDDEN") == 0 and second.count("ALREADY_DONE") == 3  # the two answered comments and the queued one
        assert len(server.created_replies) == 2


def test_a_restarted_bot_with_a_file_ledger_does_not_answer_again(tmp_path):
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        CommentBot(client, RULES, CommentLedger(tmp_path / "l.json"), ReviewQueue(tmp_path / "q.json")).sweep()
        again = CommentBot(client, RULES, CommentLedger(tmp_path / "l.json"), ReviewQueue(tmp_path / "q.json"))
        res = again.sweep()
        assert len(server.created_replies) == 2 and res.count("REPLIED") == 0 and res.count("QUEUED") == 0 and len(again.queue.items) == 1
        saved = CommentLedger(tmp_path / "l.json")
        assert saved.count(REPLY) == 2 and saved.count(HIDE) == 1  # the rows are on disk, not only rediscovered from the page


def test_a_reply_by_an_earlier_run_with_no_ledger_is_adopted_not_repeated():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        client.reply(ids["price"], "Hand written answer")
        res = CommentBot(client, RULES).sweep([post])
        adopted = [o for o in res.outcomes if o.status == "ADOPTED"]
        assert len(adopted) == 1 and adopted[0].comment_id == ids["price"]
        assert [c["message"] for c in server.replies_by_page(ids["price"])] == ["Hand written answer"]


def test_a_reply_whose_answer_was_lost_is_found_and_not_posted_twice():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "how much?")
        server.lose_answers = 1
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        out = bot.process(client.get_comment(cid))
        assert out.status == "ADOPTED" and len(server.replies_by_page(cid)) == 1
        assert bot.process(client.get_comment(cid)).status == "ALREADY_DONE" and len(server.replies_by_page(cid)) == 1


def test_a_reply_that_never_arrived_is_not_resent_and_goes_to_a_person():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "how much?")
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        pending = client.get_comment(cid)
        # the reply POST is dropped before it is applied; the two reads around it answer normally
        server.faults.extend([Fault(0, drop=True)] * 0)
        real_reply = client.reply

        def dropped(comment_id, message):
            server.faults.append(Fault(0, drop=True))
            return real_reply(comment_id, message)

        client.reply = dropped  # type: ignore[method-assign]
        out = bot.process(pending)
        assert out.status == "UNKNOWN" and server.replies_by_page(cid) == [] and cid in bot.queue.items
        client.reply = real_reply  # type: ignore[method-assign]
        again = bot.process(pending)
        assert again.status == "UNKNOWN" and server.replies_by_page(cid) == []


def test_a_throttled_reply_releases_its_claim_and_the_next_sweep_answers_once():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server, max_wait=1.0)
        bot = CommentBot(client, RULES)
        server.throttle(1, minutes=30)
        first = bot.sweep([post])
        assert first.stopped_by is not None
        later = bot.sweep([post])
        assert later.stopped_by is None
        assert len(server.replies_by_page(ids["price"])) == 1 and len(server.replies_by_page(ids["ship"])) == 1 and server.comments[ids["spam"]]["is_hidden"] is True


def test_a_dry_run_changes_nothing_and_names_what_it_would_do():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        bot = CommentBot(client, RULES, dry_run=True)
        res = bot.sweep([post])
        assert res.count("PLANNED") == 4 and not [r for r in server.requests if r.method != "GET"] and bot.queue.items == {}


def test_a_failed_hide_is_recorded_and_not_retried_by_the_next_sweep():
    with FakeMetaPage() as server:
        post, ids = world(server)
        server.deny_hide.add(ids["spam"])
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        assert bot.sweep([post]).count("FAILED") == 1
        hits = len([r for r in server.requests if r.method == "POST" and r.path.endswith("/" + ids["spam"])])
        assert bot.sweep([post]).count("FAILED") == 0 and len([r for r in server.requests if r.method == "POST" and r.path.endswith("/" + ids["spam"])]) == hits


def test_a_persons_answer_for_a_queued_comment_is_carried_out_with_the_same_guards():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        bot.sweep([post])
        assert bot.apply_review(ids["refund"], "reply", "Sorry about that, please message us.").status == "REPLIED"
        assert bot.queue.items[ids["refund"]]["status"] == "closed" and len(server.replies_by_page(ids["refund"])) == 1
        with pytest.raises(ValueError):
            bot.apply_review(ids["refund"], "reply")
        with pytest.raises(KeyError):
            bot.apply_review("nope", "leave")
        assert bot.apply_review(ids["refund"], "reply", "again").status == "ALREADY_DONE" and len(server.replies_by_page(ids["refund"])) == 1


# ------------------------------------------------------------------------------------------- the webhook
def signed(server: FakeMetaPage, body: bytes, secret: str = APP_SECRET) -> dict[str, str]:
    return {"X-Hub-Signature-256": sign(secret, body), "Content-Type": "application/json"}


def test_the_verification_request_echoes_the_challenge_only_for_the_right_token():
    rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: None)
    ok = rx.verify({"hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": VERIFY_TOKEN})
    assert ok.status == 200 and ok.body == b"1158201444"
    for q in ({"hub.mode": "subscribe", "hub.challenge": "1", "hub.verify_token": "nope"}, {"hub.mode": "unsubscribe", "hub.challenge": "1", "hub.verify_token": VERIFY_TOKEN},
              {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN}):
        assert rx.verify(q).status == 403


def test_a_new_comment_notification_reaches_the_handler_once_with_its_fields():
    with FakeMetaPage() as server:
        post = server.add_post()
        cid = server.add_comment(post, "How much?")
        got: list[PageComment] = []
        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, got.append)
        body = server.webhook_body(cid)
        assert rx.handle(signed(server, body), body).status == 200 and rx.handle(signed(server, body), body).status == 200
        assert len(got) == 1 and got[0].id == cid and got[0].message == "How much?" and got[0].post_id == post and got[0].from_id == "9001"


def test_the_signature_is_checked_over_the_raw_bytes_before_the_body_is_read():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        got: list[PageComment] = []
        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, got.append)
        body = server.webhook_body(cid)
        assert rx.handle({}, body).status == 401
        assert rx.handle({"X-Hub-Signature-256": sign("other-secret", body)}, body).status == 401
        assert rx.handle({"X-Hub-Signature-256": sign(APP_SECRET, body)[len("sha256="):]}, body).status == 401  # no sha256= prefix
        assert rx.handle({"X-Hub-Signature-256": sign(APP_SECRET, body + b" ")}, body).status == 401
        respaced = json.dumps(json.loads(body), indent=1).encode()  # a parsed and re-serialised body is other bytes
        assert rx.handle({"X-Hub-Signature-256": sign(APP_SECRET, body)}, respaced).status == 401
        assert rx.handle({"X-Hub-Signature-256": sign("other-secret", b"not json")}, b"not json").status == 401  # unsigned garbage is a 401, never a parse error
        assert rx.handle({"X-Hub-Signature-256": sign(APP_SECRET, b"not json")}, b"not json").status == 400
        assert got == [] and rx.refused.count("bad_signature") == 6


def test_a_batch_with_a_repeated_comment_hands_it_over_once_and_edits_are_ignored():
    with FakeMetaPage() as server:
        post = server.add_post()
        a, b = server.add_comment(post, "a"), server.add_comment(post, "b")
        got: list[str] = []
        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: got.append(c.id))
        body = server.webhook_body(a, b, a)
        assert rx.handle(signed(server, body), body).status == 200 and got == [a, b]
        fresh = server.add_comment(post, "never seen by the receiver")
        edited = server.webhook_body(fresh, verb="edited")
        assert rx.handle(signed(server, edited), edited).status == 200 and got == [a, b]
        other = json.dumps({"object": "user", "entry": []}).encode()
        assert rx.handle(signed(server, other), other).status == 200 and got == [a, b]


def test_a_handler_that_fails_gets_the_batch_again_and_only_the_failed_one_is_retried():
    with FakeMetaPage() as server:
        post = server.add_post()
        a, b = server.add_comment(post, "a"), server.add_comment(post, "b")
        calls: list[str] = []
        flaky = {"left": 1}

        def handler(c: PageComment) -> None:
            calls.append(c.id)
            if c.id == b and flaky["left"]:
                flaky["left"] -= 1
                raise RuntimeError("boom")

        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, handler)
        body = server.webhook_body(a, b)
        assert rx.handle(signed(server, body), body).status == 500 and calls == [a, b]
        assert rx.handle(signed(server, body), body).status == 200 and calls == [a, b, b]
        assert rx.handle(signed(server, body), body).status == 200 and calls == [a, b, b]


def test_an_oversized_or_non_object_body_is_refused():
    rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: None)
    big = b" " * (1024 * 1024 + 1)
    assert rx.handle({}, big).status == 413
    arr = b"[]"
    assert rx.handle({"X-Hub-Signature-256": sign(APP_SECRET, arr)}, arr).status == 400


def test_the_webhook_and_the_sweep_both_seeing_a_comment_make_one_reply():
    with FakeMetaPage() as server:
        post = server.add_post()
        cid = server.add_comment(post, "how much is it")
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: bot.process(c))
        body = server.webhook_body(cid)
        rx.handle(signed(server, body), body)
        bot.sweep([post])
        rx.handle(signed(server, body), body)
        bot.process(client.get_comment(cid))
        assert len(server.replies_by_page(cid)) == 1


# ------------------------------------------------------------------------------------------- seeded random worlds
VOCAB = ["how much is this", "price?", "do you deliver", "shipping time", "click here", "free money", "i want a refund", "lawyer", "love it", "nice", "cost for two",
         "is it allergic safe", "", "price and shipping", "www.spam.com", "ok"]


@pytest.mark.parametrize("seed", range(40))
def test_random_worlds_never_repeat_a_reply_or_touch_a_comment_the_rules_leave(seed, tmp_path):
    rng = random.Random(seed)
    with FakeMetaPage() as server:
        posts = [server.add_post() for _ in range(rng.randint(1, 3))]
        ids: list[str] = []
        for _ in range(rng.randint(5, 30)):
            parent = rng.choice(posts + ids[-3:]) if ids else rng.choice(posts)
            ids.append(server.add_comment(parent, rng.choice(VOCAB), from_id=rng.choice(["9001", "9002", PAGE_ID])))
        client, _ = make(server, max_wait=rng.choice([1.0, 600.0]))
        ledger_path = tmp_path / ("l%d.json" % seed) if rng.random() < 0.5 else None
        bot = CommentBot(client, RULES, CommentLedger(ledger_path), ReviewQueue())
        rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: bot.process(c))
        original = {cid: dict(server.comments[cid]) for cid in ids}
        preexisting = {cid: len(server.replies_by_page(cid)) for cid in ids}  # the world seeds some Page-written comments under others
        decided = {cid: decide(client.get_comment(cid), RULES, PAGE_ID).action for cid in ids}
        for _ in range(rng.randint(3, 8)):
            for _ in range(rng.randint(0, 3)):
                kind = rng.choice(["throttle", "lose", "lose", "badthrottle"])
                if kind == "throttle":
                    server.throttle(1, minutes=rng.choice([0.5, 30]), code=rng.choice([4, 17, 32, 613, 80001]))
                elif kind == "lose":
                    server.lose_answers += 1
                else:
                    server.throttle(1, minutes=1, code=17)
            step = rng.choice(["sweep", "webhook", "both", "restart"])
            if step in ("sweep", "both"):
                bot.sweep(posts)
            if step in ("webhook", "both"):
                body = server.webhook_body(*[c for c in rng.sample(ids, min(len(ids), 4)) if c in server.comments])
                rx.handle(signed(server, body), body)
                rx.handle(signed(server, body), body)
            if step == "restart":
                bot = CommentBot(client, RULES, CommentLedger(ledger_path), bot.queue)
                rx = MetaWebhookReceiver(APP_SECRET, VERIFY_TOKEN, lambda c: bot.process(c))
        server.faults.clear()
        server._throttle.clear()
        server.lose_answers = 0
        for _ in range(3):  # quiet sweeps settle whatever a throttle deferred
            bot.sweep(posts)
        for cid in ids:
            mine = [r for r in server.created_replies if server.comments[r]["parent"] == cid]  # replies this bot made, not comments seeded by the world
            assert len(mine) <= 1, "comment %s was answered %d times" % (cid, len(mine))
            assert not (mine and preexisting[cid]), "comment %s already had a reply from the Page and was answered again" % cid
            if decided[cid] in (LEAVE, REVIEW):
                assert mine == [], "a %s comment was answered" % decided[cid]
                assert server.comments[cid]["is_hidden"] == original[cid]["is_hidden"], "a %s comment was hidden" % decided[cid]
            if decided[cid] == REPLY:
                assert len(mine) == 1 or preexisting[cid] or cid in bot.queue.items, "a reply-intent comment was never answered and was not queued: ledger %r, comment %r" % (bot.ledger.get(cid, REPLY), original[cid])
                assert server.comments[cid]["is_hidden"] is False
            if decided[cid] == HIDE:
                assert server.comments[cid]["is_hidden"] is True and mine == []
        assert len(bot.queue.items) == len(set(bot.queue.items))


def test_a_receiver_with_an_empty_app_secret_verifies_nothing_even_a_signature_made_with_an_empty_key_empty_secret():
    with FakeMetaPage() as server:
        cid = server.add_comment(server.add_post(), "x")
        got: list[PageComment] = []
        rx = MetaWebhookReceiver("", VERIFY_TOKEN, got.append)
        body = server.webhook_body(cid)
        assert rx.handle({"X-Hub-Signature-256": sign("", body)}, body).status == 401 and got == []


def test_the_client_never_shows_its_token_in_its_repr_never_shows_the_token():
    client = MetaPageClient("secret-page-token-123", "555")
    assert "secret-page-token-123" not in repr(client) and "555" in repr(client)
    client.close()


def test_a_reply_throttled_at_the_post_releases_its_claim_and_is_answered_once_later_throttled_reply_keeps_claim():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server, max_wait=1.0)
        bot = CommentBot(client, RULES)
        comment = client.get_comment(ids["price"])
        real_own_reply = client.own_reply
        client.own_reply = lambda cid: None  # type: ignore[method-assign]
        server.throttle(1, minutes=30)  # the next request is the POST of the reply
        first = bot.process(comment)
        assert first.status == "DEFERRED" and bot.ledger.get(ids["price"], REPLY) is None and server.replies_by_page(ids["price"]) == []
        client.own_reply = real_own_reply  # type: ignore[method-assign]
        assert bot.process(comment).status == "REPLIED" and len(server.replies_by_page(ids["price"])) == 1


def test_a_persons_answer_that_failed_leaves_the_comment_open_in_the_queue_failed_review_stays_open():
    with FakeMetaPage() as server:
        post, ids = world(server)
        client, _ = make(server)
        bot = CommentBot(client, RULES)
        bot.sweep([post])
        server.deny_hide.add(ids["refund"])
        out = bot.apply_review(ids["refund"], "hide")
        assert out.status == "FAILED" and bot.queue.items[ids["refund"]]["status"] == "open"
