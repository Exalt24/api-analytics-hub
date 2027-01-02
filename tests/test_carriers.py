"""Looking a carrier's code up by its name, with 17TRACK's published list answered by the test."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.orchestration import carriers

LIST = [
    {"key": 7047, "_name": "DHL eCommerce US", "_country_iso": "US"},
    {"key": 100001, "_name": "DHL Express", "_country_iso": ""},
    {"key": 7041, "_name": "DHL Paket", "_country_iso": "DE"},
    {"key": 21051, "_name": "USPS", "_country_iso": "US"},
    {"key": 190271, "_name": "Sunyou DHL Line"},
    {"_name": "No code"},
]


@pytest.fixture()
def answers(monkeypatch):
    asked: list[str] = []
    said = {"response": httpx.Response(200, json=LIST)}

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return said["response"]

    monkeypatch.setattr(carriers, "TRANSPORT", httpx.MockTransport(handle))
    monkeypatch.setattr(carriers, "_kept", None)
    monkeypatch.delenv("TRACK17_CARRIERS_URL", raising=False)
    return said, asked


def find(words: str, limit: int = 8):
    return asyncio.run(carriers.search(words, limit))


def test_every_word_typed_is_in_the_name_and_names_starting_with_it_come_first(answers):
    matches, total = find("dhl")
    assert [c["name"] for c in matches] == ["DHL Paket", "DHL Express", "DHL eCommerce US", "Sunyou DHL Line"] and total == 4
    assert find("ecommerce DHL") == ([{"code": 7047, "name": "DHL eCommerce US", "country": "US"}], 1)
    assert find("dhl", limit=2)[1] == 4 and len(find("dhl", limit=2)[0]) == 2
    assert find("no code") == ([], 0) and find("   ") == ([], 0)


def test_the_list_is_fetched_once_a_day(answers):
    said, asked = answers
    find("dhl")
    find("usps")
    assert asked == [carriers.LIST_URL]


@pytest.mark.parametrize("response", [httpx.Response(503), httpx.Response(200, text="<html>"), httpx.Response(200, json={"code": 0}), httpx.Response(200, json=[])])
def test_a_list_that_cannot_be_read_is_said_so_and_asked_for_again(answers, response):
    said, asked = answers
    said["response"] = response
    with pytest.raises(carriers.Unreadable):
        find("dhl")
    said["response"] = httpx.Response(200, json=LIST)
    assert find("usps")[1] == 1 and len(asked) == 2
