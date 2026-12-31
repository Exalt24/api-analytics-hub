"""The Dropbox client against the stand-in in app/connectors/dropbox_fake.py (written from docs/vendor-contract/dropbox).

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * the content hash is the vendor's 4 MiB block algorithm whatever the chunk sizes the bytes arrive in, and the empty file hashes as the page says;
  * a file up to `single_max` goes in one request and a larger one in an upload session (start, append at the right offsets, finish with the last chunk), for every size around the edges;
  * the hash the vendor stores is compared after, a different hash or size is refused, and a missing hash falls back to size and says so;
  * an add never overwrites (409 is a ConflictError, not retried), autorename and overwrite do what they say, a path with non-ASCII characters is safe in the argument header;
  * a lost answer is settled by looking, never by a blind second write: a single upload, an append (the 409 names the offset held, also when only part landed) and a finish;
  * a shared link is made once, an existing one is reused, a lost answer to the create does not make a second;
  * a folder is listed to the last page and followed by its cursor, a reset cursor is refused and recovered, a watcher moves its cursor only when told the work is done;
  * 429 waits the Retry-After seconds; 401 is not retried; the webhook answers the challenge with the safe headers and checks the signature over the raw bytes before it reads anything;
  * a client given a refresh token asks for an access token when it first needs one, again shortly before it ends and once after a 401, and a code is traded once;
  * seeded random worlds of sizes, chunk sizes, faults and existing files.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.dropbox_fake import APP_KEY, APP_SECRET, REFRESH, TOKEN, FakeDropbox, server_hash  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.orchestration.dropbox import (  # noqa: E402
    ConflictError, ContentHasher, ContentMismatch, CursorReset, DropboxClient, DropboxWebhookReceiver, FolderWatcher, arg_header, content_hash, exchange_code, sign)
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402


def make(server: FakeDropbox, **kw):
    slept: list[float] = []
    client = DropboxClient(kw.pop("token", TOKEN), api_url=server.url + "/2", content_url=server.url + "/2", sleep=slept.append, **kw)
    return client, slept


def blob(n: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(n)


# ------------------------------------------------------------------------------------------- the content hash
def test_the_empty_file_hashes_as_the_page_says_and_each_block_edge_matches_the_long_way():
    assert content_hash(b"") == hashlib.sha256(b"").hexdigest() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    for n in (1, 4 * 1024 * 1024 - 1, 4 * 1024 * 1024, 4 * 1024 * 1024 + 1, 8 * 1024 * 1024, 9 * 1024 * 1024 + 7):
        data = blob(n)
        assert content_hash(data) == server_hash(data), n


def test_the_hash_does_not_depend_on_how_the_bytes_arrive():
    data = blob(9 * 1024 * 1024 + 123, seed=5)
    want = server_hash(data)
    rng = random.Random(9)
    for _ in range(5):
        h, i = ContentHasher(), 0
        while i < len(data):
            step = rng.choice([1, 17, 4096, 4 * 1024 * 1024, 5 * 1024 * 1024])
            h.update(data[i:i + step])
            i += step
        assert h.hexdigest() == want and h.size == len(data)


def test_the_argument_header_is_ascii_compact_json_with_the_delete_character_escaped():
    h = arg_header({"path": "/café/файл\x7f.txt", "mode": "add"})
    assert h.isascii() and "\x7f" not in h and " " not in h
    assert json.loads(h) == {"path": "/café/файл\x7f.txt", "mode": "add"} and "\\u007f" in h


# ------------------------------------------------------------------------------------------- single and session uploads
def test_a_small_file_goes_in_one_request_with_the_argument_in_the_header_and_is_verified_by_hash():
    with FakeDropbox() as server:
        client, _ = make(server)
        res = client.upload("/Reports/Q4 – café.txt", b"hello")
        sent = server.requests[0]
        assert sent.path == "/2/files/upload" and sent.body == b"hello" and sent.headers["authorization"] == "Bearer " + TOKEN
        assert json.loads(sent.headers["dropbox-api-arg"]) == {"path": "/Reports/Q4 – café.txt", "mode": "add", "autorename": False} and sent.headers["dropbox-api-arg"].isascii()
        assert (res.via, res.verified, res.size, res.chunks) == ("single", "hash", 5, 1) and res.content_hash == content_hash(b"hello")
        assert server.files["/reports/q4 – café.txt"]["data"] == b"hello"


@pytest.mark.parametrize("size", [0, 1, 5, 6, 10, 11, 20, 21, 29, 30, 31, 59, 60])
def test_every_size_around_the_edges_arrives_whole_whichever_path_it_takes(size):
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        data = blob(size, seed=size)
        res = client.upload("/f.bin", data)
        assert server.files["/f.bin"]["data"] == data and res.verified == "hash" and res.content_hash == server_hash(data)
        assert res.via == ("single" if size <= 5 else "session")
        paths = [r.path for r in server.requests]
        if size > 5:
            assert paths[0] == "/2/files/upload_session/start" and paths[-1] == "/2/files/upload_session/finish" and server.sessions == {}
            offsets = [json.loads(r.headers["dropbox-api-arg"])["cursor"]["offset"] for r in server.requests[1:]]
            assert offsets == sorted(offsets) and offsets[0] == min(size, 10)  # the first chunk went with the start


def test_a_session_sends_start_then_appends_at_each_offset_and_the_last_chunk_with_the_finish():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        client.upload("/f.bin", blob(25))
        seen = [(r.path.rsplit("/", 1)[1], len(r.body), (json.loads(r.headers["dropbox-api-arg"]).get("cursor") or {}).get("offset")) for r in server.requests]
        assert seen == [("start", 10, None), ("append_v2", 10, 10), ("finish", 5, 20)]
        assert json.loads(server.requests[0].headers["dropbox-api-arg"]) == {"close": False}
        assert json.loads(server.requests[2].headers["dropbox-api-arg"])["commit"] == {"path": "/f.bin", "mode": "add", "autorename": False}


def test_a_file_on_disk_is_streamed_in_chunks_and_never_read_whole_into_one_request(tmp_path):
    with FakeDropbox() as server:
        data = blob(95, seed=3)
        f = tmp_path / "big.bin"
        f.write_bytes(data)
        client, _ = make(server, single_max=20, chunk_size=30)
        res = client.upload("/big.bin", f)
        assert res.via == "session" and res.chunks == 4 and max(len(r.body) for r in server.requests) == 30 and server.files["/big.bin"]["data"] == data


@pytest.mark.parametrize("single_max,chunk", [(0, 10), (150 * 1024 * 1024 + 1, 10), (10, 0), (10, 150 * 1024 * 1024 + 1)])
def test_a_threshold_past_what_the_vendor_documents_is_refused(single_max, chunk):
    with pytest.raises(ValueError):
        DropboxClient(TOKEN, single_max=single_max, chunk_size=chunk)


@pytest.mark.parametrize("path", ["a.txt", "/dir/", ""])
def test_a_path_that_is_not_a_dropbox_path_is_refused_before_any_request(path):
    with FakeDropbox() as server:
        client, _ = make(server)
        with pytest.raises(ValueError):
            client.upload(path, b"x")
        assert server.requests == []


# ------------------------------------------------------------------------------------------- verification
def test_a_stored_file_whose_hash_is_not_the_one_sent_is_refused():
    with FakeDropbox() as server:
        server.faults.append(Fault(200, {".tag": "file", "name": "f", "path_display": "/f.txt", "id": "id:1", "size": 5, "content_hash": "0" * 64}))
        client, _ = make(server)
        with pytest.raises(ContentMismatch, match="content_hash"):
            client.upload("/f.txt", b"hello")


def test_without_a_hash_the_size_is_compared_and_said_so_and_a_wrong_size_is_refused():
    with FakeDropbox() as server:
        server.faults.append(Fault(200, {".tag": "file", "name": "f", "path_display": "/f.txt", "id": "id:1", "size": 5}))
        client, _ = make(server)
        assert client.upload("/f.txt", b"hello").verified == "size"
        server.faults.append(Fault(200, {".tag": "file", "name": "f", "path_display": "/g.txt", "id": "id:2", "size": 4}))
        with pytest.raises(ContentMismatch, match="bytes"):
            client.upload("/g.txt", b"hello")
        server.faults.append(Fault(200, {".tag": "file", "name": "f", "path_display": "/h.txt", "id": "id:3", "size": 99, "content_hash": "0" * 64}))
        assert client.upload("/h.txt", b"hello", verify=False).verified == "none"


# ------------------------------------------------------------------------------------------- modes and conflicts
def test_add_never_overwrites_and_the_conflict_is_typed_and_not_retried():
    with FakeDropbox() as server:
        client, slept = make(server)
        client.upload("/f.txt", b"one")
        with pytest.raises(ConflictError) as exc:
            client.upload("/F.TXT", b"two")  # paths are case insensitive
        assert exc.value.tag == "path" and "conflict" in str(exc.value) and slept == [] and server.files["/f.txt"]["data"] == b"one"
        assert len([r for r in server.requests if r.path.endswith("/upload")]) == 2


def test_autorename_makes_a_second_file_and_overwrite_replaces():
    with FakeDropbox() as server:
        client, _ = make(server)
        client.upload("/f.txt", b"one")
        assert client.upload("/f.txt", b"two", autorename=True).path == "/f (1).txt" and client.upload("/f.txt", b"three", autorename=True).path == "/f (2).txt"
        client.upload("/f.txt", b"new", mode="overwrite")
        assert server.files["/f.txt"]["data"] == b"new" and server.files["/f (1).txt"]["data"] == b"two"


# ------------------------------------------------------------------------------------------- lost answers
def test_a_single_upload_whose_answer_was_lost_is_found_by_its_hash_not_written_twice():
    with FakeDropbox() as server:
        client, _ = make(server)
        server.lose_answers = 1
        res = client.upload("/f.txt", b"hello")
        assert res.verified == "hash" and len(server.files) == 1 and len([r for r in server.requests if r.path.endswith("/files/upload")]) == 1


def test_a_single_upload_that_never_arrived_is_sent_again_once():
    with FakeDropbox() as server:
        client, _ = make(server)
        server.faults.append(Fault(0, drop=True))
        res = client.upload("/f.txt", b"hello")
        assert res.verified == "hash" and len(server.files) == 1 and len([r for r in server.requests if r.path.endswith("/files/upload")]) == 2


def test_a_lost_answer_with_a_different_file_now_at_the_path_is_a_conflict_not_a_success():
    with FakeDropbox() as server:
        server.put("/f.txt", b"someone else's")
        client, _ = make(server)
        server.faults.append(Fault(0, drop=True))
        with pytest.raises(ConflictError):
            client.upload("/f.txt", b"mine")
        assert server.files["/f.txt"]["data"] == b"someone else's"
        assert len([r for r in server.requests if r.path.endswith("/files/upload")]) == 1  # looked, found another file, never resent


def test_an_append_whose_answer_was_lost_is_not_appended_twice():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        server.lose_on = ["append_v2"]
        data = blob(35)
        client.upload("/f.bin", data)
        assert server.files["/f.bin"]["data"] == data
        appends = [r for r in server.requests if r.path.endswith("append_v2")]
        assert len(appends) == 3  # two real ones and the resend of the one whose answer was lost, which the 409 settled


def test_an_append_that_landed_only_in_part_is_continued_from_the_offset_the_vendor_holds():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        server.partial_append = 4
        data = blob(35, seed=8)
        client.upload("/f.bin", data)
        assert server.files["/f.bin"]["data"] == data
        resend = [json.loads(r.headers["dropbox-api-arg"])["cursor"]["offset"] for r in server.requests if r.path.endswith("append_v2")]
        assert resend == [10, 10, 14, 20]  # the resend at 10 learned the vendor held 14, the rest went at 14, and the next chunk at 20


def test_an_append_the_vendor_places_behind_us_is_refused_not_papered_over():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        # the first append is answered with a 409 saying the session holds fewer bytes than this client believes
        server.faults.extend([Fault(200, {"session_id": "pid_upload_session:99"}), Fault(409, {"error_summary": "incorrect_offset/..", "error": {".tag": "incorrect_offset", "correct_offset": 3}})])
        with pytest.raises(ApiError, match="holds 3 bytes"):
            client.upload("/f.bin", blob(35))


def test_an_append_conflict_without_an_offset_is_raised_as_it_is():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        server.faults.extend([Fault(200, {"session_id": "s"}), Fault(409, {"error_summary": "lookup_failed/not_found/..", "error": {".tag": "lookup_failed"}})])
        with pytest.raises(ConflictError) as exc:
            client.upload("/f.bin", blob(35))
        assert exc.value.tag == "lookup_failed"


def test_a_finish_whose_answer_was_lost_is_found_by_hash_and_a_finish_that_did_not_land_is_sent_again():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        server.lose_on = ["upload_session/finish"]
        data = blob(35, seed=2)
        res = client.upload("/f.bin", data)
        assert res.verified == "hash" and server.files["/f.bin"]["data"] == data and len(server.files) == 1
        assert len([r for r in server.requests if r.path.endswith("/finish")]) == 1
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        calls = {"n": 0}
        real = client._content_call

        def flaky(endpoint, arg, data, **kw):
            if endpoint.endswith("finish"):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OutcomeUnknown("no answer")  # before the request: it did not land
            return real(endpoint, arg, data, **kw)

        client._content_call = flaky  # type: ignore[method-assign]
        data = blob(35, seed=4)
        assert client.upload("/g.bin", data).verified == "hash" and server.files["/g.bin"]["data"] == data and calls["n"] == 2


def test_the_start_of_a_session_is_retried_after_a_lost_answer_and_the_file_is_still_whole():
    with FakeDropbox() as server:
        client, _ = make(server, single_max=5, chunk_size=10)
        server.lose_on = ["upload_session/start"]
        data = blob(35, seed=6)
        client.upload("/f.bin", data)
        assert server.files["/f.bin"]["data"] == data


# ------------------------------------------------------------------------------------------- shared links
def test_a_link_is_made_for_a_file_and_an_existing_one_is_reused_on_the_conflict():
    with FakeDropbox() as server:
        server.put("/f.txt", b"x")
        client, _ = make(server)
        first = client.create_shared_link("/f.txt")
        again = client.create_shared_link("/F.txt")
        assert first == again and first.startswith("https://www.dropbox.com/s/") and len(server.links) == 1
        assert json.loads([r for r in server.requests if r.path.endswith("list_shared_links")][0].body) == {"path": "/F.txt", "direct_only": True}


def test_a_lost_answer_to_the_create_does_not_make_a_second_link_and_still_returns_the_one():
    with FakeDropbox() as server:
        server.put("/f.txt", b"x")
        client, _ = make(server)
        server.lose_answers = 1
        url = client.create_shared_link("/f.txt")
        assert url == server.links["/f.txt"] and len(server.links) == 1


def test_a_link_for_a_missing_file_is_a_typed_conflict_and_a_409_that_names_a_link_nobody_lists_is_an_error():
    with FakeDropbox() as server:
        client, _ = make(server)
        with pytest.raises(ConflictError) as exc:
            client.create_shared_link("/nope.txt")
        assert exc.value.tag == "path"
        server.faults.append(Fault(409, {"error_summary": "shared_link_already_exists/..", "error": {".tag": "shared_link_already_exists"}}))
        with pytest.raises(ApiError, match="none is listed"):
            client.create_shared_link("/nope.txt")


# ------------------------------------------------------------------------------------------- folders
def test_a_folder_is_listed_to_the_last_page_with_the_cursor_of_each_page():
    with FakeDropbox() as server:
        for i in range(2500):
            server.put("/d/f%04d.txt" % i, b"")
        client, _ = make(server)
        listing = client.list_folder("/d", limit=1000)
        assert len(listing.entries) == 2500 and len({e["id"] for e in listing.entries}) == 2500
        calls = [r.path.rsplit("/", 2)[-2:] for r in server.requests]
        assert calls == [["files", "list_folder"], ["list_folder", "continue"], ["list_folder", "continue"]]
        assert json.loads(server.requests[0].body) == {"path": "/d", "recursive": False, "limit": 1000}
        for bad in (0, 2001):
            with pytest.raises(ValueError):
                client.list_folder("/d", limit=bad)


def test_a_folder_cursor_that_does_not_advance_is_refused_not_looped():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        client, _ = make(server)
        stuck = {"entries": [], "cursor": "same", "has_more": True}
        server.faults.extend([Fault(200, stuck), Fault(200, stuck), Fault(200, stuck)])
        with pytest.raises(ApiError, match="did not advance"):
            client.list_folder("/d")
        assert len(server.requests) <= 3


def test_shared_links_are_listed_to_the_last_page():
    with FakeDropbox() as server:
        client, _ = make(server)
        server.faults.extend([Fault(200, {"links": [{"url": "https://x/1"}], "has_more": True, "cursor": "c1"}), Fault(200, {"links": [{"url": "https://x/2"}], "has_more": False, "cursor": "c2"})])
        assert client.list_shared_links("/f.txt") == ["https://x/1", "https://x/2"]
        assert json.loads(server.requests[1].body)["cursor"] == "c1"


def test_recursive_listing_reaches_subfolders_and_a_missing_folder_is_none_for_find_file():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        server.put("/d/sub/b.txt", b"22")
        client, _ = make(server)
        assert sorted(e["name"] for e in client.list_folder("/d").entries) == ["a.txt"]
        assert sorted(e["name"] for e in client.list_folder("/d", recursive=True).entries) == ["a.txt", "b.txt"]
        assert client.find_file("/nowhere/x.txt") is None and client.find_file("/d/a.txt")["size"] == 1


def test_the_cursor_returns_only_what_changed_since_including_a_deletion_and_a_reset_cursor_is_refused():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        server.put("/d/b.txt", b"2")
        client, _ = make(server)
        base = client.list_folder("/d")
        server.put("/d/c.txt", b"3")
        server.remove("/d/a.txt")
        changes = client.list_folder_continue(base.cursor)
        assert [(e[".tag"], e["name"]) for e in changes.entries] == [("file", "c.txt"), ("deleted", "a.txt")]
        assert client.list_folder_continue(changes.cursor).entries == []
        with pytest.raises(CursorReset):
            client.list_folder_continue("garbage")


def test_a_watcher_moves_its_cursor_only_when_the_work_is_committed_and_recovers_from_a_reset():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        client, _ = make(server)
        w = FolderWatcher(client, "/d")
        first = w.poll()
        assert [e["name"] for e in first.entries] == ["a.txt"]
        w.commit(first)
        server.put("/d/b.txt", b"2")
        got = w.poll()
        assert [e["name"] for e in got.entries] == ["b.txt"]
        assert [e["name"] for e in w.poll().entries] == ["b.txt"]  # not committed: asked again
        w.commit(got)
        assert w.poll().entries == []
        w.cursor = "garbage"
        assert sorted(e["name"] for e in w.poll().entries) == ["a.txt", "b.txt"]  # reset: everything is offered again


# ------------------------------------------------------------------------------------------- rate limits and auth
def test_a_429_waits_the_retry_after_seconds_and_without_a_header_backs_off():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        client, slept = make(server)
        server.throttle(1, retry_after=7)
        client.list_folder("/d")
        assert slept == [7.0]
        server.throttle(1, retry_after=None)
        client.list_folder("/d")
        assert slept == [7.0, 1.0]


def test_a_wait_longer_than_the_client_may_sleep_is_handed_back_and_a_write_is_not_applied():
    with FakeDropbox() as server:
        client, slept = make(server, max_wait=10.0)
        server.throttle(1, retry_after=300)
        with pytest.raises(RateLimitedError) as exc:
            client.upload("/f.txt", b"x")
        assert exc.value.retry_after == 300.0 and slept == [] and server.files == {}


def test_a_429_on_a_write_is_waited_out_and_then_applied_once():
    with FakeDropbox() as server:
        client, slept = make(server)
        server.throttle(2, retry_after=2)
        client.upload("/f.txt", b"x")
        assert slept == [2.0, 2.0] and len(server.files) == 1


def test_a_bad_token_is_an_auth_error_and_not_retried():
    with FakeDropbox() as server:
        client, slept = make(server, token="wrong")
        with pytest.raises(AuthError):
            client.upload("/f.txt", b"x")
        assert len(server.requests) == 1 and slept == []


# ------------------------------------------------------------------------------------------- the webhook
def hook(handler=None):
    calls: list[str] = []
    return DropboxWebhookReceiver(APP_SECRET, handler or calls.append), calls


def test_the_challenge_is_echoed_with_the_two_safe_headers():
    rx, _ = hook()
    ok = rx.challenge({"challenge": "abc123"})
    assert ok.status == 200 and ok.body == b"abc123" and ok.headers == {"Content-Type": "text/plain", "X-Content-Type-Options": "nosniff"}
    assert rx.challenge({}).status == 400
    assert b"<script>" in rx.challenge({"challenge": "<script>"}).body and rx.challenge({"challenge": "<script>"}).headers["Content-Type"] == "text/plain"


def test_the_signature_is_checked_over_the_raw_bytes_before_the_body_is_read():
    server = FakeDropbox()
    rx, calls = hook()
    body = server.webhook_body("dbid:AAA")
    good = {"X-Dropbox-Signature": sign(APP_SECRET, body)}
    assert rx.handle({}, body).status == 403
    assert rx.handle({"X-Dropbox-Signature": sign("other", body)}, body).status == 403
    assert rx.handle({"X-Dropbox-Signature": sign(APP_SECRET, body).upper()}, body).status == 403  # hex digest compared as sent
    respaced = json.dumps(json.loads(body), indent=1).encode()
    assert rx.handle(good, respaced).status == 403
    assert rx.handle({"X-Dropbox-Signature": sign("other", b"not json")}, b"not json").status == 403  # unsigned garbage is a 403, never a parse error
    assert rx.handle({"X-Dropbox-Signature": sign(APP_SECRET, b"not json")}, b"not json").status == 400
    assert calls == [] and rx.refused.count("bad_signature") == 5
    assert rx.handle(good, body).status == 200 and calls == ["dbid:AAA"]


@pytest.mark.parametrize("payload", [b"[]", b'{"list_folder": {}}', b'{"list_folder": {"accounts": "x"}}', b'{"list_folder": {"accounts": [1]}}', b'{"delta": {}}'])
def test_a_signed_but_malformed_notification_is_a_400(payload):
    rx, calls = hook()
    assert rx.handle({"X-Dropbox-Signature": sign(APP_SECRET, payload)}, payload).status == 400 and calls == []


def test_each_distinct_account_is_one_piece_of_work_and_a_failing_handler_is_a_500_after_the_others_ran():
    server = FakeDropbox()
    calls: list[str] = []

    def handler(a: str) -> None:
        calls.append(a)
        if a == "dbid:BBB":
            raise RuntimeError("boom")

    rx, _ = hook(handler)
    body = server.webhook_body("dbid:AAA", "dbid:BBB", "dbid:AAA", "dbid:CCC")
    assert rx.handle({"X-Dropbox-Signature": sign(APP_SECRET, body)}, body).status == 500 and calls == ["dbid:AAA", "dbid:BBB", "dbid:CCC"] and rx.failures == 1
    assert rx.handle({"X-Dropbox-Signature": sign(APP_SECRET, b"x" * (1024 * 1024 + 1))}, b"x" * (1024 * 1024 + 1)).status == 413


def test_a_notification_delivered_twice_hands_each_file_over_once_through_the_watcher():
    with FakeDropbox() as server:
        server.put("/d/a.txt", b"1")
        client, _ = make(server)
        watcher = FolderWatcher(client, "/d")
        handled: list[str] = []

        def on_account(account: str) -> None:
            changes = watcher.poll()
            handled.extend(e["name"] for e in changes.entries)
            watcher.commit(changes)

        rx = DropboxWebhookReceiver(APP_SECRET, on_account)
        body = server.webhook_body("dbid:AAA")
        sig = {"X-Dropbox-Signature": server.webhook_signature(body)}
        rx.handle(sig, body)
        rx.handle(sig, body)
        server.put("/d/b.txt", b"2")
        rx.handle(sig, body)
        rx.handle(sig, body)
        assert handled == ["a.txt", "b.txt"]


# ------------------------------------------------------------------------------------------- seeded random worlds
@pytest.mark.parametrize("seed", range(60))
def test_random_uploads_end_whole_or_typed_and_never_corrupt_or_duplicate(seed):
    rng = random.Random(seed)
    with FakeDropbox() as server:
        client, slept = make(server, single_max=rng.choice([1, 5, 20, 1000]), chunk_size=rng.choice([3, 10, 25]), max_wait=rng.choice([1.0, 600.0]))
        paths = ["/a/%s.bin" % chr(97 + i) for i in range(rng.randint(1, 4))]
        for p in paths:
            if rng.random() < 0.4:
                server.put(p, blob(rng.randint(0, 40), seed=rng.randint(0, 99)))
        for _ in range(rng.randint(2, 6)):
            path = rng.choice(paths)
            data = blob(rng.randint(0, 80), seed=rng.randint(0, 99))
            mode = rng.choice(["add", "add", "overwrite"])
            for _ in range(rng.randint(0, 3)):
                kind = rng.choice(["lose", "lose_on", "drop", "throttle", "partial"])
                if kind == "lose":
                    server.lose_answers += 1
                elif kind == "lose_on":
                    server.lose_on.append(rng.choice(["upload_session/start", "append_v2", "upload_session/finish"]))
                elif kind == "drop":
                    server.faults.append(Fault(0, drop=True))
                elif kind == "throttle":
                    server.throttle(1, retry_after=rng.choice([1, 30]))
                else:
                    server.partial_append = rng.randint(1, 5)
            before = {k: dict(v) for k, v in server.files.items()}
            try:
                res = client.upload(path, data, mode=mode, autorename=False)
            except (ConflictError, RateLimitedError, ApiError, OutcomeUnknown) as err:
                if isinstance(err, ConflictError):
                    assert mode == "add" and path.lower() in before, "a conflict on a path that was free"
                # a typed failure leaves the old file as it was, or a whole new one that the lost answer hid: never a half file
                now = server.files.get(path.lower())
                if now is not None:
                    assert now["data"] == data or (path.lower() in before and now["data"] == before[path.lower()]["data"]), "a half or foreign file was left at %s" % path
            else:
                assert server.files[path.lower()]["data"] == data and res.content_hash == server_hash(data) and res.verified == "hash"
            server.faults.clear()
            server._throttle.clear()
            server.lose_answers, server.lose_on, server.partial_append = 0, [], None
        assert len(server.files) == len({k for k in server.files}) and all(" (1)" not in k for k in server.files)
        assert server.sessions == {} or all(isinstance(v, bytearray) for v in server.sessions.values())  # an abandoned session is allowed to be left open: it expires


# ------------------------------------------------------------------------------------------- access that lasts
def lasting(server: FakeDropbox, clock=lambda: 0.0, **kw):
    given = {"refresh_token": REFRESH, "app_key": APP_KEY, "app_secret": APP_SECRET, **kw}
    return DropboxClient(api_url=server.url + "/2", content_url=server.url + "/2", sleep=lambda _: None, clock=clock, **given)


def asked(server: FakeDropbox) -> int:
    return sum(r.path == "/oauth2/token" for r in server.requests)


def test_an_access_token_is_asked_for_when_first_needed_kept_and_renewed_before_it_ends():
    with FakeDropbox() as server:
        now = [0.0]
        client = lasting(server, clock=lambda: now[0])
        assert asked(server) == 0
        client.list_folder("")
        client.list_folder("")
        assert asked(server) == 1
        now[0] = 14400 - 301
        client.list_folder("")
        assert asked(server) == 1
        now[0] = 14400 - 300
        client.list_folder("")
        assert asked(server) == 2


def test_a_refused_access_token_is_renewed_once_and_a_second_refusal_is_said():
    with FakeDropbox() as server:
        client = lasting(server)
        client.list_folder("")
        server.expire()
        client.list_folder("")
        assert asked(server) == 2
        server.faults.extend([Fault(401, {"error_summary": "expired_access_token/"}), Fault(200, {"access_token": "another", "expires_in": 14400}),
                              Fault(401, {"error_summary": "expired_access_token/"})])
        with pytest.raises(AuthError):
            client.list_folder("")
        assert not server.faults


def test_a_refused_refresh_token_is_a_refused_credential_and_a_client_needs_the_app_beside_it():
    with FakeDropbox() as server:
        with pytest.raises(AuthError, match="invalid_grant"):
            lasting(server, refresh_token="revoked").list_folder("")
        with pytest.raises(AuthError, match="invalid_client"):
            lasting(server, app_secret="wrong").list_folder("")
    with pytest.raises(ValueError):
        DropboxClient(refresh_token=REFRESH)


def test_a_code_is_traded_once_and_never_sent_again_after_a_lost_answer():
    with FakeDropbox() as server:
        refresh, granted = exchange_code(server.approve(), APP_KEY, APP_SECRET, api_url=server.url + "/2")
        assert refresh in server.refresh_tokens and "files.content.write" in granted
        before = len(server.requests)
        server.faults.append(Fault(503, {"error": "temporarily unavailable"}))
        with pytest.raises(OutcomeUnknown):
            exchange_code(server.approve(), APP_KEY, APP_SECRET, api_url=server.url + "/2")
        assert len(server.requests) == before + 1
