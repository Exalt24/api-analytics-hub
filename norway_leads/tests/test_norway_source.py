from __future__ import annotations

import gzip
import io
import json

import httpx
import pytest

from norway_leads import source
from norway_leads.alerts import alert
from norway_leads.tests.fixtures import FakeRegister, bulk_file, entity


@pytest.mark.parametrize("block", [1, 7, 64, 1 << 20])
def test_the_array_reads_the_same_in_any_block_size(block):
    items = [entity(1, 'Navn med "tegn", [klammer] og }'), entity(2)]
    assert list(source.iter_json_array(io.StringIO(json.dumps(items, indent=1)), block)) == items
    assert list(source.iter_json_array(io.StringIO("[]"), block)) == []


@pytest.mark.parametrize("text", ['[{"a": 1}, {"a"', '[{"a": 1}', '[{"a": 1},', '{"a": 1}', "[1, 2]", ""])
def test_a_short_or_wrong_file_raises_and_never_looks_whole(text):
    with pytest.raises(source.SourceError):
        list(source.iter_json_array(io.StringIO(text), 4))


def test_a_cut_gzip_file_raises(tmp_path):
    path = bulk_file(tmp_path / "bulk.json.gz", [entity(n) for n in range(200)])
    path.write_bytes(path.read_bytes()[:-40])
    with pytest.raises(source.SourceError):
        list(source.iter_bulk(path))


def _client(*answers):
    queue = list(answers)

    def handle(request):
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_a_busy_or_failing_source_is_retried_with_doubling_pauses():
    pauses: list[float] = []
    http = _client(httpx.ConnectError("down"), httpx.Response(503), httpx.Response(429, headers={"retry-after": "30"}),
                   httpx.Response(200, json={"ok": 1}))
    assert source.get_json(http, "https://register.invalid/x", sleep=pauses.append) == {"ok": 1}
    assert pauses == [2.0, 4.0, 30]


def test_retries_end_in_an_error_and_a_wrong_request_is_not_retried():
    pauses: list[float] = []
    with pytest.raises(source.SourceError, match="after 3 attempts"):
        source.get_json(_client(*[httpx.Response(500)] * 3), "https://register.invalid/x", attempts=3, sleep=pauses.append)
    assert pauses == [2.0, 4.0]
    with pytest.raises(source.SourceError, match="HTTP 400"):
        source.get_json(_client(httpx.Response(400)), "https://register.invalid/x", sleep=pauses.append)
    assert len(pauses) == 2


def test_download_asks_for_the_documented_type_and_replaces_the_file_only_when_whole(tmp_path):
    body = gzip.compress(b"[]")
    seen = []

    def handle(request):
        seen.append(request.headers["accept"])
        if len(seen) == 1:
            return httpx.Response(200, headers={"content-length": str(len(body) + 5)}, stream=httpx.ByteStream(body))
        return httpx.Response(200, headers={"content-length": str(len(body)), "last-modified": "Thu, 01 Jan 2026 04:00:00 GMT"},
                              stream=httpx.ByteStream(body))

    target = tmp_path / "bulk.json.gz"
    produced = source.download_bulk(httpx.Client(transport=httpx.MockTransport(handle)), target, sleep=lambda _: None)
    assert produced == "2026-01-01T04:00:00+00:00" and target.read_bytes() == body
    assert seen == [source.BULK_ACCEPT] * 2


@pytest.mark.parametrize("header,made", [
    ("Thu Dec 24 04:27:56 CET 2026", "2026-12-24T04:27:56+00:00"), ("Thu, 01 Jan 2026 04:00:00 +0100", "2026-01-01T04:00:00+01:00"),
    ("yesterday", ""), (None, ""),
])
def test_the_file_time_is_read_in_the_form_the_server_sends_it(header, made):
    assert source._production_time(header) == made


def test_a_failed_download_leaves_the_old_file(tmp_path):
    target = tmp_path / "bulk.json.gz"
    target.write_bytes(b"old")
    with pytest.raises(source.SourceError):
        source.download_bulk(_client(*[httpx.Response(502)] * 2), target, attempts=2, sleep=lambda _: None)
    assert target.read_bytes() == b"old"


def test_the_feed_is_walked_by_update_id_not_by_page():
    register = FakeRegister()
    for number in range(7):
        register.change(entity(number))
    events = list(source.iter_updates(register.client(), since="2026-01-01T00:00:00.000Z", page=3))
    assert [event["oppdateringsid"] for event in events] == [1, 2, 3, 4, 5, 6, 7]
    assert [request.url.params.get("oppdateringsid") for request in register.requests] == [None, "4", "7"]
    assert register.requests[0].url.params["dato"] == "2026-01-01T00:00:00.000Z"
    assert all("page" not in request.url.params for request in register.requests)
    register.requests.clear()
    assert [event["oppdateringsid"] for event in source.iter_updates(register.client(), after_id=5, page=3)] == [6, 7]
    assert register.requests[0].url.params["oppdateringsid"] == "6"


def test_a_business_missing_from_a_search_answer_is_asked_for_before_it_counts_as_gone():
    register = FakeRegister()
    for number in (1, 2):
        register.change(entity(number))
    register.hidden_from_search.add("999000002")
    found, gone = source.fetch_entities(register.client(), ["999000001", "999000002", "999000003"])
    assert [item["organisasjonsnummer"] for item in found] == ["999000001", "999000002"] and gone == ["999000003"]


def test_the_alert_posts_to_the_webhook_and_a_broken_webhook_does_not_raise(caplog):
    posted = []

    def handle(request):
        posted.append(json.loads(request.content))
        return httpx.Response(200 if len(posted) == 1 else 500)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    assert alert("feed down", "https://hooks.invalid/secret-token", http) is True
    assert alert("feed down", "https://hooks.invalid/secret-token", http) is False
    assert posted[0] == {"text": "norway_leads: feed down"}
    assert alert("feed down", "file:///etc/passwd") is False and alert("feed down") is False
    assert "secret-token" not in caplog.text and "ALERT: feed down" in caplog.text
