"""The Help Scout client, the Google reviews client and the support queue against stand-in servers, over real HTTP on 127.0.0.1.

They prove the requests built, how the documented response shapes are read, paging, token renewal, rate limits and the ranking rules. They do not
prove either vendor accepts a request: the servers are written from the vendors' public pages and no account was called.
"""
from __future__ import annotations

import random
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.connectors.base import AuthExpired, AuthRevoked, RateLimited, UpstreamBroken  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.support.fakes import FakeHelpScout, FakeReviews  # noqa: E402
from app.support.google_reviews import GoogleReviewsClient, Review  # noqa: E402
from app.support.helpscout import Conversation, HelpScoutClient  # noqa: E402
from app.support.priority import build_queue, rank, unknown_tags  # noqa: E402
from vendor_helpers import Sleeps, client, retrier, run  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def at(hours: float) -> datetime:
    return NOW - timedelta(hours=hours)


def stamp(hours: float) -> str:
    return at(hours).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(ident, *, customer=1, tags=(), hours=1, status="active", waiting=True):
    out = {"id": ident, "number": 100 + ident, "subject": "s%d" % ident, "status": status, "createdAt": stamp(hours),
           "primaryCustomer": {"id": customer}, "tags": [{"tag": t} for t in tags]}
    if waiting:
        out["customerWaitingSince"] = {"time": stamp(hours)}
    return out


def conv(ident, *, customer=1, tags=(), hours=1.0, status="active", waiting=True):
    return Conversation(ident, 100 + ident, "s%d" % ident, status, tuple(tags), customer, at(hours), at(hours) if waiting else None)


def review(name="r", stars=1, hours=1.0, answered=False):
    return Review(name, "A", stars, "bad", at(hours), answered)


@pytest.fixture()
def hs():
    with FakeHelpScout() as fake:
        yield fake


@pytest.fixture()
def gr():
    with FakeReviews() as fake:
        yield fake


def helpscout(server, sleeps=None, secret="secret"):
    return HelpScoutClient(app_id="app", app_secret=secret, base_url=server.url, client=client(), retrier=retrier(sleeps))


def google(server, sleeps=None, token="google-token"):
    return GoogleReviewsClient(location=server.location, access_token=token, base_url=server.url, client=client(), retrier=retrier(sleeps))


def stored(server, ident, stars="ONE", **extra):
    return dict({"name": "%s/reviews/r%d" % (server.location, ident), "starRating": stars, "createTime": stamp(5),
                 "reviewer": {"displayName": "N"}}, **extra)


# ------------------------------------------------------------------ Help Scout

def test_every_page_of_conversations_is_read_with_the_status_asked(hs):
    hs.conversations = [row(i) for i in range(1, 6)] + [row(6, status="closed"), row(7, status="pending")]
    got = run(helpscout(hs).conversations())
    assert [c.id for c in got] == [1, 2, 3, 4, 5, 7]
    lists = [r for r in hs.requests if r.path == "/v3/conversations"]
    assert len(lists) == 3 and all(r.query["status"] == "open" for r in lists)


def test_history_is_asked_with_created_since(hs):
    hs.conversations = [row(1, hours=1), row(2, hours=500, status="closed")]
    got = run(helpscout(hs).conversations(status="all", created_since=at(100)))
    assert [c.id for c in got] == [1]
    assert hs.requests[-1].query["createdSince"] == stamp(100)


def test_no_conversations_is_an_empty_list(hs):
    assert run(helpscout(hs).conversations()) == []


def test_one_token_is_reused_and_an_expired_one_is_replaced(hs):
    api = helpscout(hs)
    hs.conversations = [row(1)]

    async def twice():
        await api.conversations()
        await api.conversations()
        assert hs.issued == ["token-1"]
        hs.valid.clear()
        return await api.conversations()

    assert len(run(twice())) == 1
    assert hs.issued == ["token-1", "token-2"]


def test_wrong_secret_is_auth_expired_and_is_not_in_the_message(hs):
    with pytest.raises(AuthExpired) as caught:
        run(helpscout(hs, secret="wrong-SECRET").conversations())
    assert "wrong-SECRET" not in str(caught.value)


def test_a_403_is_revoked(hs):
    hs.faults.append(Fault(403))
    with pytest.raises(AuthRevoked):
        run(helpscout(hs).conversations())


def test_rate_limit_waits_the_seconds_help_scout_gives(hs):
    hs.faults.append(Fault(429, {}, {"X-RateLimit-Retry-After": "7"}))
    sleeps = Sleeps()
    run(helpscout(hs, sleeps).conversations())
    assert sleeps.calls == [7.0]


def test_a_long_rate_limit_is_handed_back(hs):
    hs.faults.append(Fault(429, {}, {"X-RateLimit-Retry-After": "600"}))
    with pytest.raises(RateLimited):
        run(helpscout(hs, Sleeps()).conversations())


def test_a_server_error_is_retried(hs):
    hs.faults.append(Fault(503))
    assert run(helpscout(hs, Sleeps()).conversations()) == []


def test_a_next_link_to_another_host_is_refused(hs):
    token = {"access_token": "t"}
    page = {"_links": {"next": {"href": "http://example.invalid/v3/conversations?cursor=1"}}}
    hs.faults += [Fault(200, token), Fault(200, page)]
    with pytest.raises(UpstreamBroken, match="leaves"):
        run(helpscout(hs).conversations())


def test_a_next_link_that_repeats_is_refused(hs):
    page = {"_links": {"next": {"href": hs.url + "/v3/conversations?cursor=1"}}}
    hs.faults += [Fault(200, {"access_token": "t"}), Fault(200, page), Fault(200, page)]
    with pytest.raises(UpstreamBroken, match="do not end"):
        run(helpscout(hs).conversations())


def test_customer_and_all_tag_pages(hs):
    hs.customers[9] = {"id": 9, "firstName": "Vernon", "lastName": "Bear", "organization": "Acme", "conversationCount": 4}
    hs.tag_names = ["a", "b", "c", "d", "e"]
    got = run(helpscout(hs).customer(9))
    assert (got.name, got.organization, got.conversation_count) == ("Vernon Bear", "Acme", 4)
    assert run(helpscout(hs).tags()) == ["a", "b", "c", "d", "e"]


def test_adding_a_tag_keeps_the_others(hs):
    hs.conversations = [row(1, tags=["billing"])]
    api = helpscout(hs)

    async def add():
        (found,) = await api.conversations()
        return await api.add_tags(found, "urgent", "Billing")

    assert run(add()) == ("billing", "urgent")
    assert hs.conversations[0]["tags"] == [{"tag": "billing"}, {"tag": "urgent"}]


def test_a_tag_already_there_writes_nothing(hs):
    hs.conversations = [row(1, tags=["VIP"])]
    api = helpscout(hs)

    async def add():
        (found,) = await api.conversations()
        await api.add_tags(found, "vip")

    run(add())
    assert not [r for r in hs.requests if r.method == "PUT"]


# ------------------------------------------------------------------ Google reviews

def test_every_page_of_reviews_is_read(gr):
    gr.reviews = [stored(gr, i) for i in range(5)]
    got = run(google(gr).reviews())
    assert len(got) == 5 and len(gr.requests) == 3
    assert gr.requests[0].query["pageSize"] == "50" and gr.requests[1].query["pageToken"] == "2"


def test_no_reviews_is_an_empty_list(gr):
    assert run(google(gr).reviews()) == []


def test_reply_state_and_anonymous_reviewer(gr):
    gr.reviews = [stored(gr, 1, reviewReply={"comment": "x", "reviewReplyState": "REJECTED"}),
                  stored(gr, 2, reviewReply={"comment": "x", "reviewReplyState": "APPROVED"}, reviewer={"isAnonymous": True, "displayName": "Z"})]
    first, second = run(google(gr).reviews())
    assert (first.answered, second.answered, second.reviewer) == (False, True, "Anonymous")


def test_an_unknown_star_rating_is_refused(gr):
    gr.reviews = [stored(gr, 1, stars="STAR_RATING_UNSPECIFIED")]
    with pytest.raises(UpstreamBroken):
        run(google(gr).reviews())


def test_reply_is_sent_to_that_review(gr):
    gr.reviews = [stored(gr, 1)]
    run(google(gr).reply(gr.reviews[0]["name"], "Sorry about that"))
    assert gr.requests[-1].method == "PUT" and gr.requests[-1].path.endswith("/reviews/r1/reply")
    assert gr.reviews[0]["reviewReply"]["comment"] == "Sorry about that"


@pytest.mark.parametrize("name, comment", [
    ("accounts/1/locations/3/reviews/r1", "hello"),
    ("accounts/1/locations/2/reviews/../x", "hello"),
    ("accounts/1/locations/2/reviews/r1", "   "),
    ("accounts/1/locations/2/reviews/r1", "é" * 2049),
])
def test_a_bad_reply_is_refused_before_any_request(gr, name, comment):
    with pytest.raises(ValueError):
        run(google(gr).reply(name, comment))
    assert gr.requests == []


def test_google_errors(gr):
    with pytest.raises(AuthExpired):
        run(google(gr, token="old").reviews())
    gr.faults.append(Fault(403))
    with pytest.raises(AuthRevoked):
        run(google(gr).reviews())
    gr.faults.append(Fault(429))
    sleeps = Sleeps()
    run(google(gr, sleeps).reviews())
    assert len(sleeps.calls) == 1


# ------------------------------------------------------------------ ranking

def ranked(conversations=(), history=(), reviews=(), weights=None):
    return rank(conversations, history, reviews, tag_weights=weights or {}, now=NOW)


def test_tag_weights_count_once_each_without_regard_to_case():
    (item,) = ranked([conv(1, tags=["Site-Down", "site-down", "other"], hours=0)], weights={"SITE-DOWN": 100})
    assert item.score == 100


def test_waiting_is_one_point_an_hour_up_to_72():
    assert ranked([conv(1, hours=5.9)])[0].score == 5
    assert ranked([conv(1, hours=500)])[0].score == 72
    assert ranked([conv(1, hours=500, waiting=False)])[0].score == 0


def test_history_counts_other_recent_conversations_of_that_customer_only():
    current = conv(1, hours=0)
    history = [current, conv(2, hours=10, status="closed"), conv(2, hours=10, status="closed"), conv(3, hours=20, status="closed"),
               conv(4, customer=2), conv(5, status="spam"), conv(6, hours=24 * 91)]
    assert ranked([current], history)[0].score == 10
    assert ranked([current], [conv(i) for i in range(2, 20)])[0].score == 25


def test_only_active_and_pending_are_queued():
    queue = ranked([conv(1), conv(2, status="pending"), conv(3, status="closed"), conv(4, status="spam")])
    assert sorted(i.ref for i in queue) == ["101", "102"]


def test_only_unanswered_low_reviews_are_queued():
    queue = ranked(reviews=[review("a", 1), review("b", 2), review("c", 3), review("d", 4), review("e", 1, answered=True)])
    assert [(i.ref, i.score) for i in queue] == [("a", 61), ("b", 46), ("c", 26)]


def test_highest_score_first_and_the_longer_wait_wins_a_tie():
    queue = ranked([conv(1, hours=1, tags=["x"]), conv(2, hours=3), conv(3, hours=50, waiting=False), conv(4, hours=60, waiting=False)],
                   weights={"x": 2})
    assert [i.ref for i in queue] == ["102", "101", "104", "103"]


def test_a_weighted_tag_the_account_lacks_is_named():
    assert unknown_tags({"Billing": 1, "bilng": 1}, ["billing"]) == ["bilng"]


def test_queue_built_from_both_servers(hs, gr):
    hs.conversations = [row(1, customer=5, tags=["billing"], hours=3), row(2, customer=5, hours=30, status="closed")]
    gr.reviews = [stored(gr, 1, stars="TWO")]
    queue = run(build_queue(helpscout(hs), google(gr), tag_weights={"billing": 30}, now=NOW))
    assert [(i.kind, i.score) for i in queue] == [("review", 50), ("conversation", 38)]
    assert not [r for r in hs.requests if r.method == "PUT"] and not [r for r in gr.requests if r.method == "PUT"]


def test_demo_command_prints_the_broken_site_first():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "support_queue.py"), "--demo"], capture_output=True, encoding="utf-8", timeout=90)
    assert out.returncode == 0, out.stderr
    assert "white screen" in out.stdout.splitlines()[0]


# ------------------------------------------------------------------ seeded random worlds

@pytest.mark.parametrize("seed", range(40))
def test_random_worlds_over_http(seed):
    """Random tickets and reviews, small pages, faults between runs and state that flips: the queue holds exactly the open tickets and the
    unanswered low reviews, once each, highest score first, and every score is the sum its reasons name."""
    rnd = random.Random(seed)
    weights = {"Billing": rnd.randint(1, 50), "site-down": rnd.randint(1, 200)}
    with FakeHelpScout(page_size=rnd.randint(1, 4)) as hs, FakeReviews(page_size=rnd.randint(1, 4)) as gr:
        api, reviews_api = helpscout(hs, Sleeps()), google(gr, Sleeps())

        async def steps():
            next_id = 0
            for _ in range(4):
                for _ in range(rnd.randint(0, 6)):
                    next_id += 1
                    hs.conversations.append(row(next_id, customer=rnd.randint(1, 3), hours=rnd.choice([0, 1, 71, 72, 73, 24 * 89, 24 * 91]),
                                                status=rnd.choice(["active", "pending", "closed", "spam"]),
                                                tags=rnd.sample(["billing", "Site-Down", "billing-question"], rnd.randint(0, 2)),
                                                waiting=rnd.random() < 0.8))
                    extra = {"reviewReply": {"reviewReplyState": rnd.choice(["PENDING", "APPROVED", "REJECTED"])}} if rnd.random() < 0.4 else {}
                    gr.reviews.append(stored(gr, next_id, stars=rnd.choice(["ONE", "TWO", "THREE", "FOUR", "FIVE"]), **extra))
                for ticket in hs.conversations:
                    if rnd.random() < 0.2:
                        ticket["status"] = rnd.choice(["active", "closed"])
                if rnd.random() < 0.3:
                    hs.valid.clear()
                if rnd.random() < 0.3:
                    hs.faults.append(Fault(rnd.choice([429, 500, 503])))
                queue = await build_queue(api, reviews_api, tag_weights=weights, now=NOW)

                open_numbers = {str(r["number"]) for r in hs.conversations if r["status"] in ("active", "pending")}
                low = {r["name"] for r in gr.reviews if r["starRating"] in ("ONE", "TWO", "THREE")
                       and (r.get("reviewReply") or {}).get("reviewReplyState", "REJECTED") == "REJECTED"}
                got = [(i.kind, i.ref) for i in queue]
                assert len(got) == len(set(got))
                assert {ref for kind, ref in got if kind == "conversation"} == open_numbers
                assert {ref for kind, ref in got if kind == "review"} == low
                assert [i.score for i in queue] == sorted((i.score for i in queue), reverse=True)
                for item in queue:
                    assert item.score == sum(int(reason.rsplit(" ", 1)[1]) for reason in item.reasons)
                for item in (i for i in queue if i.kind == "conversation"):
                    ticket = next(r for r in hs.conversations if str(r["number"]) == item.ref)
                    named = {t["tag"].casefold() for t in ticket["tags"]} & {"billing", "site-down"}
                    assert sorted(r.split()[1] for r in item.reasons if r.startswith("tag ")) == sorted(named)

        run(steps())