"""Pinterest and Bluesky publishing against stand-ins that follow the vendors' public pages."""
import base64
import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.social import PublishError
from app.social.bluesky import BlueskyClient, graphemes, link_facets
from app.social.pinterest import PinterestClient


def client_for(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def pinterest(seen, pin_status=201):
    def handler(request):
        seen.append(request)
        if request.url.path == "/v5/oauth/token":
            if request.headers["Authorization"] != "Basic " + base64.b64encode(b"id:secret").decode():
                return httpx.Response(401, json={})
            return httpx.Response(200, json={"access_token": "pina_1", "refresh_token": "pinr_1"})
        if request.headers["Authorization"] != "Bearer pina_1":
            return httpx.Response(401, json={})
        return httpx.Response(pin_status, json={"id": "987"})

    return PinterestClient("id", "secret", http=client_for(handler))


def test_pinterest_exchanges_a_code_and_refreshes_with_a_form_body():
    seen = []
    client = pinterest(seen)
    assert client.exchange_code("abc", "https://app.test/cb")["access_token"] == "pina_1"
    client.refresh("pinr_1")
    assert parse_qs(seen[0].content.decode()) == {"grant_type": ["authorization_code"], "code": ["abc"],
                                                  "redirect_uri": ["https://app.test/cb"]}
    assert parse_qs(seen[1].content.decode()) == {"grant_type": ["refresh_token"], "refresh_token": ["pinr_1"]}


def test_pinterest_creates_an_image_pin():
    seen = []
    assert pinterest(seen).create_pin("pina_1", "b1", "https://cdn.test/a.png", title="T") == "987"
    assert json.loads(seen[0].content) == {"board_id": "b1", "title": "T",
                                           "media_source": {"source_type": "image_url", "url": "https://cdn.test/a.png"}}


@pytest.mark.parametrize("status", [401, 429, 500])
def test_pinterest_reports_a_refused_pin_once(status):
    seen = []
    with pytest.raises(PublishError) as e:
        pinterest(seen, pin_status=status).create_pin("pina_1", "b1", "https://cdn.test/a.png")
    assert e.value.status == status and len(seen) == 1


def bluesky(records, expire_first=False):
    state = {"expire": expire_first, "calls": []}

    def handler(request):
        method = request.url.path.rsplit("/", 1)[1]
        state["calls"].append(method)
        token = request.headers.get("Authorization", "")
        if method == "com.atproto.server.createSession":
            if json.loads(request.content)["password"] != "app-pass":
                return httpx.Response(401, json={"error": "AuthenticationRequired"})
            return httpx.Response(200, json={"accessJwt": "a1", "refreshJwt": "r1", "did": "did:plc:x"})
        if method == "com.atproto.server.refreshSession":
            assert token == "Bearer r1"
            return httpx.Response(200, json={"accessJwt": "a2", "refreshJwt": "r2", "did": "did:plc:x"})
        if state["expire"]:
            state["expire"] = False
            return httpx.Response(400, json={"error": "ExpiredToken"})
        if method == "com.atproto.repo.uploadBlob":
            return httpx.Response(200, json={"blob": {"$type": "blob", "size": len(request.content)}})
        records.append(json.loads(request.content))
        return httpx.Response(200, json={"uri": "at://did:plc:x/app.bsky.feed.post/1", "cid": "c"})

    return BlueskyClient("shop.test", "app-pass", http=client_for(handler)), state


def test_bluesky_posts_text_images_and_a_link():
    records = []
    client, state = bluesky(records)
    uri = client.publish("New drop: https://shop.test/new.", images=[(b"png", "image/png", "a shirt")])
    record = records[0]["record"]
    assert uri.startswith("at://") and records[0]["repo"] == "did:plc:x"
    assert record["embed"]["images"][0] == {"alt": "a shirt", "image": {"$type": "blob", "size": 3}}
    assert record["facets"][0]["features"][0]["uri"] == "https://shop.test/new"


@pytest.mark.parametrize("prefix", ["", "plain ", "café ", "✨ ☕ ", "👨‍👩‍👧 "])
def test_link_positions_are_utf8_bytes(prefix):
    text = prefix + "https://a.test/x, then more"
    index = link_facets(text)[0]["index"]
    assert text.encode()[index["byteStart"]:index["byteEnd"]] == b"https://a.test/x"


def test_an_expired_token_is_refreshed_and_the_post_sent_once():
    records = []
    client, state = bluesky(records, expire_first=True)
    client.publish("hello")
    assert len(records) == 1 and "com.atproto.server.refreshSession" in state["calls"]


def test_an_address_written_with_www_is_a_link():
    facets = link_facets("See www.example.com/sale. Mail sam@www.example.com, awww.so cute.")
    assert [f["features"][0]["uri"] for f in facets] == ["https://www.example.com/sale"]
    assert facets[0]["index"] == {"byteStart": 4, "byteEnd": 4 + len("www.example.com/sale")}


@pytest.mark.parametrize("text, seen", [("\U0001F468\u200d\U0001F469\u200d\U0001F467", 1), ("\U0001F1F5\U0001F1ED\U0001F1FA\U0001F1F8", 2),
                                        ("\U0001F44D\U0001F3FD", 1), ("e\u0301", 1), ("1\ufe0f\u20e3", 1), ("a\r\nb", 3), ("", 0)])
def test_characters_are_counted_as_a_reader_sees_them(text, seen):
    assert graphemes(text) == seen


def test_a_post_of_300_characters_with_emoji_is_taken():
    records = []
    client, _ = bluesky(records)
    client.publish("a" * 299 + "\U0001F468\u200d\U0001F469\u200d\U0001F467")
    assert len(records) == 1


def test_bluesky_refuses_a_bad_password_and_oversized_posts():
    records = []
    client, state = bluesky(records)
    for bad in ({"text": "x" * 301}, {"text": "x", "images": [(b"0" * 1_000_001, "image/png", "")]}, {"text": ""}):
        with pytest.raises(ValueError):
            client.publish(**bad)
    assert state["calls"] == []
    client._password = "wrong"
    with pytest.raises(PublishError):
        client.publish("hi")
    assert records == []


@pytest.mark.parametrize("error, may_exist", [(httpx.ConnectError, False), (httpx.ConnectTimeout, False), (httpx.ReadTimeout, True),
                                              (httpx.RemoteProtocolError, True)])
def test_only_a_create_call_that_reached_the_network_may_have_made_the_post(error, may_exist):
    def handler(request):
        if request.url.path.endswith(("createSession", "/oauth/token")):
            return httpx.Response(200, json={"accessJwt": "a", "refreshJwt": "r", "did": "did:plc:x", "access_token": "t"})
        raise error("gone", request=request)

    for make in (lambda: PinterestClient("id", "secret", http=client_for(handler)).create_pin("t", "b1", "https://cdn.test/a.png"),
                 lambda: BlueskyClient("shop.bsky.social", "pass", http=client_for(handler)).publish("hello")):
        with pytest.raises(PublishError) as e:
            make()
        assert e.value.may_exist is may_exist and "no answer" in str(e.value)


@pytest.mark.parametrize("text,linked", [
    ("see https://en.wikipedia.org/wiki/Mercury_(planet)", "https://en.wikipedia.org/wiki/Mercury_(planet)"),
    ("see https://en.wikipedia.org/wiki/Mercury_(planet).", "https://en.wikipedia.org/wiki/Mercury_(planet)"),
    ("(see https://example.test/a)", "https://example.test/a"),
    ("(see https://example.test/a).", "https://example.test/a"),
])
def test_a_bracket_the_address_opened_stays_part_of_the_link(text, linked):
    assert link_facets(text)[0]["features"][0]["uri"] == linked
