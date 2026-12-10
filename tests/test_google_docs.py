"""The Google Docs client against the stand-in in app/connectors/google_docs_fake.py (written from docs/vendor-contract/google).

Pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * every index is in UTF-16 code units (an emoji is two), so a heading after an emoji is styled on the right range;
  * an append puts the text before the body's final newline, closes a half-written last paragraph first, styles each block by its own range and sets the trailing empty paragraph back to normal text;
  * several inserts at once are issued highest index first, and two at one index keep their order;
  * every append is guarded by the revision it read; a lost answer is settled by reading (never appended twice); a collaborator who wrote in between makes the plan again;
  * the document reads back as the paragraphs written, the PDF export is checked to be a PDF and under 10 MB, the trash is read back;
  * seeded random worlds of blocks, emoji, lost answers, throttles and collaborator edits against a plain list model.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.google_docs_fake import TOKEN, FakeGoogleDocs  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, OutcomeUnknown, RateLimitedError  # noqa: E402
from app.orchestration.google_docs import (  # noqa: E402
    ExportTooLarge, GoogleDocsClient, Heading, Paragraph, WriteConflict, end_index, full_text, paragraphs, plan_append, plan_inserts, u16len)


def make(server: FakeGoogleDocs, **kw):
    slept: list[float] = []
    client = GoogleDocsClient(kw.pop("token", TOKEN), docs_url=server.url + "/v1", drive_url=server.url + "/drive/v3", sleep=slept.append, **kw)
    return client, slept


def batch_bodies(server: FakeGoogleDocs):
    return [json.loads(r.body) for r in server.requests if r.path.endswith(":batchUpdate")]


# ------------------------------------------------------------------------------------------- index arithmetic
def test_the_length_is_in_utf16_code_units():
    assert (u16len("abc"), u16len("😄"), u16len("é"), u16len("日本"), u16len("a😄b")) == (3, 2, 1, 2, 4)


def test_an_empty_document_gets_one_insert_at_index_1_and_styles_by_each_blocks_own_range():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Plan")
        doc = client.get(ref.id)
        assert end_index(doc) == 2 and paragraphs(doc) == [("NORMAL_TEXT", "")]
        reqs, new, start, end = plan_append(doc, [Heading("Intro"), Paragraph("Body 😄 text")])
        assert reqs[0] == {"insertText": {"location": {"index": 1}, "text": "Intro\nBody 😄 text\n"}}
        ranges = [(r["updateParagraphStyle"]["range"]["startIndex"], r["updateParagraphStyle"]["range"]["endIndex"], r["updateParagraphStyle"]["paragraphStyle"]["namedStyleType"]) for r in reqs[1:]]
        assert ranges[0] == (1, 7, "HEADING_1")
        assert ranges[1] == (7, 7 + u16len("Body 😄 text") + 1, "NORMAL_TEXT") and ranges[2][0] == ranges[1][1] and ranges[2][1] == ranges[2][0] + 1
        assert (start, end) == (1, 1 + u16len("Intro\nBody 😄 text\n"))
        assert new == "Intro\nBody 😄 text\n\n"


def test_append_then_read_back_gives_the_paragraphs_with_their_styles_and_an_unstyled_tail():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Report")
        res = client.append(ref.id, [Heading("Summary", 1), Paragraph("First line 😄."), Heading("Detail", 2), Paragraph("日本語 and é")])
        assert client.read(ref.id) == [("HEADING_1", "Summary"), ("NORMAL_TEXT", "First line 😄."), ("HEADING_2", "Detail"), ("NORMAL_TEXT", "日本語 and é"), ("NORMAL_TEXT", "")]
        assert res.attempts == 1 and res.revision.startswith("rev")
        client.append(ref.id, [Heading("More"), Paragraph("again")])
        assert client.read(ref.id)[-3:] == [("HEADING_1", "More"), ("NORMAL_TEXT", "again"), ("NORMAL_TEXT", "")] and len(client.read(ref.id)) == 7


def test_a_half_written_last_paragraph_is_closed_before_the_next_block():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Half")
        server.docs[ref.id].paras[-1][1] = "typed by hand"
        client.append(ref.id, [Heading("Next")])
        assert client.read(ref.id) == [("NORMAL_TEXT", "typed by hand"), ("HEADING_1", "Next"), ("NORMAL_TEXT", "")]


def test_the_range_after_an_emoji_lands_on_the_right_paragraph_not_one_unit_off():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Emoji")
        client.append(ref.id, [Paragraph("😄😄😄"), Heading("After the faces")])
        doc = client.get(ref.id)
        assert paragraphs(doc)[:2] == [("NORMAL_TEXT", "😄😄😄"), ("HEADING_1", "After the faces")]
        assert [el["startIndex"] for el in doc["body"]["content"][1:3]] == [1, 8]


@pytest.mark.parametrize("bad", ["", "   ", "two\nlines", "a\rb"])
def test_a_block_that_is_empty_or_holds_a_newline_is_refused_before_any_request(bad):
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("x")
        n = len(server.requests)
        with pytest.raises(ValueError):
            client.append(ref.id, [Paragraph(bad)])
        assert len(server.requests) == n


def test_a_heading_level_outside_1_to_6_and_an_empty_list_are_refused():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("x")
        for blocks in ([Heading("a", 0)], [Heading("a", 7)], []):
            with pytest.raises(ValueError):
                client.append(ref.id, blocks)


# ------------------------------------------------------------------------------------------- write backwards
def apply_inserts(original: str, requests: list[dict]) -> str:
    """The vendor's rule on a plain string: each insertion goes at its index in the text as it is when the request runs."""
    s = original
    for r in requests:
        i, t = r["insertText"]["location"]["index"], r["insertText"]["text"]
        s = s[:i - 1] + t + s[i - 1:]
    return s


def test_several_inserts_go_highest_first_so_each_index_is_the_one_in_the_original():
    original = "0123456789"
    want = "0[A]123[B]456[C]789"
    inserts = [(2, "[A]"), (5, "[B]"), (8, "[C]")]
    assert apply_inserts(original, plan_inserts(inserts)) == want
    assert apply_inserts(original, plan_inserts(list(reversed(inserts)))) == want
    assert apply_inserts(original, plan_inserts([(5, "[B]"), (2, "[A]"), (8, "[C]")])) == want
    assert [r["insertText"]["location"]["index"] for r in plan_inserts(inserts)] == [8, 5, 2]


def test_two_inserts_at_one_index_keep_the_order_given():
    assert apply_inserts("abcd", plan_inserts([(3, "X"), (3, "Y"), (1, "<"), (3, "Z")])) == "<abXYZcd"


@pytest.mark.parametrize("pair", [(0, "x"), (-3, "x"), (2, "")])
def test_an_insert_with_no_text_or_a_bad_index_is_refused(pair):
    with pytest.raises(ValueError):
        plan_inserts([pair])


def test_insert_many_writes_the_original_positions_on_a_real_document():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Ins")
        client.append(ref.id, [Paragraph("0123456789")])
        rev = client.insert_many(ref.id, [(2, "[A]"), (5, "[B]"), (8, "[C]")])
        before = client.get(ref.id)["revisionId"]
        assert client.read(ref.id)[0] == ("NORMAL_TEXT", "0[A]123[B]456[C]789") and rev.startswith("rev")
        assert [list(r["insertText"]["location"].values())[0] for r in batch_bodies(server)[-1]["requests"]] == [8, 5, 2]
        assert batch_bodies(server)[-1]["writeControl"]["requiredRevisionId"] != "" and rev == before


# ------------------------------------------------------------------------------------------- the revision guard
def test_every_write_carries_the_revision_it_read_and_one_request_holds_the_whole_append():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Guard")
        before = client.get(ref.id)["revisionId"]
        client.append(ref.id, [Heading("A"), Paragraph("b")])
        body = batch_bodies(server)[-1]
        assert body["writeControl"] == {"requiredRevisionId": before} and len([r for r in server.requests if r.path.endswith(":batchUpdate")]) == 1
        assert [next(iter(r)) for r in body["requests"]] == ["insertText", "updateParagraphStyle", "updateParagraphStyle", "updateParagraphStyle"]


def test_a_lost_answer_is_settled_by_reading_and_the_text_is_not_appended_twice():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Lost")
        server.lose_answers = 1
        res = client.append(ref.id, [Heading("Once"), Paragraph("only")])
        assert client.read(ref.id) == [("HEADING_1", "Once"), ("NORMAL_TEXT", "only"), ("NORMAL_TEXT", "")] and server.batches == 1 and res.attempts == 1


def test_a_write_that_never_arrived_is_made_again_once():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Never")
        server.faults.extend([Fault(200, client.get(ref.id)), Fault(0, drop=True)])  # the read (served from the script), then the write is dropped before the server sees it
        res = client.append(ref.id, [Paragraph("hello")])
        assert client.read(ref.id) == [("NORMAL_TEXT", "hello"), ("NORMAL_TEXT", "")] and res.attempts == 2


def test_a_collaborator_who_wrote_between_the_read_and_the_write_makes_the_plan_again_and_both_texts_stay():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Race")
        server.edit_behind(ref.id, "theirs")
        res = client.append(ref.id, [Paragraph("mine")])
        assert client.read(ref.id) == [("NORMAL_TEXT", "theirs"), ("NORMAL_TEXT", "mine"), ("NORMAL_TEXT", "")] and res.attempts == 2


def test_a_document_that_keeps_changing_is_a_typed_conflict_not_a_loop():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Busy")
        for _ in range(5):
            server.edit_behind(ref.id, "x")
        # each batch arrival applies one pending collaborator edit; the plan is always one revision behind
        original = server._batch

        def busy(doc, seen):
            server._collaborator(doc, "y")
            return original(doc, seen)

        server._batch = busy  # type: ignore[method-assign]
        with pytest.raises(WriteConflict):
            client.append(ref.id, [Paragraph("mine")], max_attempts=3)
        assert "mine" not in full_text(client.get(ref.id)) and server.batches == 3


def test_a_refused_write_on_an_unchanged_document_is_raised_not_retried():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Refused")
        server.faults.extend([Fault(200, client.get(ref.id)), Fault(400, {"error": {"code": 400, "message": "Invalid requests[0]", "status": "INVALID_ARGUMENT"}})])
        with pytest.raises(ApiError, match="Invalid requests"):
            client.append(ref.id, [Paragraph("x")])
        assert server.batches == 0


def test_a_batch_is_all_or_nothing_in_the_stand_in_too():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Atomic")
        doc = client.get(ref.id)
        good = {"insertText": {"location": {"index": 1}, "text": "kept?"}}
        bad = {"updateParagraphStyle": {"range": {"startIndex": 1, "endIndex": 99}, "paragraphStyle": {"namedStyleType": "HEADING_1"}, "fields": "namedStyleType"}}
        with pytest.raises(ApiError):
            client._batch(ref.id, [good, bad], doc["revisionId"])
        assert client.read(ref.id) == [("NORMAL_TEXT", "")]


# ------------------------------------------------------------------------------------------- limits, auth, create
def test_a_429_is_waited_out_and_a_bad_token_is_an_auth_error():
    with FakeGoogleDocs() as server:
        client, slept = make(server)
        ref = client.create("Limit")
        server.throttle(2)
        client.append(ref.id, [Paragraph("a")])
        assert len(slept) == 2 and client.read(ref.id)[0] == ("NORMAL_TEXT", "a")
        bad, _ = make(server, token="wrong")
        with pytest.raises(AuthError):
            bad.get(ref.id)
        server.throttle(10)
        tight, _ = make(server, max_retries=1)
        with pytest.raises(RateLimitedError):
            tight.get(ref.id)


def test_create_needs_a_title_and_a_lost_answer_is_not_guessed_at():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        with pytest.raises(ValueError):
            client.create("  ")
        server.faults.append(Fault(0, drop=True))
        with pytest.raises(OutcomeUnknown):
            client.create("Maybe")
        assert len(server.docs) == 0
        ref = client.create("Real")
        assert ref.id in server.docs and ref.title == "Real"


def test_a_missing_document_is_a_typed_404():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        with pytest.raises(ApiError) as exc:
            client.get("nope")
        assert exc.value.status == 404 and not isinstance(exc.value, AuthError)


# ------------------------------------------------------------------------------------------- export and trash
def test_the_pdf_export_asks_for_application_pdf_and_checks_the_bytes_are_a_pdf():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Pdf")
        client.append(ref.id, [Heading("Title"), Paragraph("body line")])
        data = client.export_pdf(ref.id)
        assert data.startswith(b"%PDF-") and b"body line" in data
        assert server.requests[-1].query == {"mimeType": "application/pdf"} and server.requests[-1].path.endswith("/export")
        server.faults.append(Fault(200, b"<html>sign in</html>"))
        with pytest.raises(ApiError, match="not a PDF"):
            client.export_pdf(ref.id)


def test_an_export_over_the_limit_is_a_typed_error_by_status_or_by_size():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Big")
        server.export_size = 1
        with pytest.raises(ExportTooLarge):
            client.export_pdf(ref.id)
        server.export_size = None
        server.faults.append(Fault(200, b"%PDF-" + b"x" * (10 * 1000 * 1000)))
        with pytest.raises(ExportTooLarge):
            client.export_pdf(ref.id)
        server.faults.append(Fault(403, {"error": {"code": 403, "message": "The user does not have permission", "status": "PERMISSION_DENIED"}}))
        with pytest.raises(AuthError):
            client.export_pdf(ref.id)


def test_trash_moves_the_file_and_reads_trashed_back():
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Bin")
        assert server.docs[ref.id].trashed is False
        assert client.trash(ref.id) is True and server.docs[ref.id].trashed is True
        patch = [r for r in server.requests if r.method == "PATCH"][0]
        assert json.loads(patch.body) == {"trashed": True} and patch.path.endswith("/" + ref.id)
        server.faults.extend([Fault(200, {}), Fault(200, {"id": ref.id, "trashed": False})])
        assert client.trash(ref.id) is False  # a trash that did not take is reported, not assumed


# ------------------------------------------------------------------------------------------- seeded random worlds
ALPHABET = ["a", "b", "é", "日", "😄", " ", "Z", "1", "🎉"]


def rand_text(rng: random.Random) -> str:
    s = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 12))).strip()
    return s or "x"


@pytest.mark.parametrize("seed", range(80))
def test_random_appends_match_a_plain_list_model_through_lost_answers_throttles_and_collaborators(seed):
    rng = random.Random(seed)
    with FakeGoogleDocs() as server:
        client, _ = make(server)
        ref = client.create("Random")
        model = [("NORMAL_TEXT", "")]
        for step in range(rng.randint(2, 7)):
            blocks = [Heading(rand_text(rng), rng.randint(1, 6)) if rng.random() < 0.4 else Paragraph(rand_text(rng)) for _ in range(rng.randint(1, 4))]
            fault = rng.choice(["none", "lose", "throttle", "collab", "collab_lose"])
            if "lose" in fault:
                server.lose_answers += 1
            if fault == "throttle":
                server.throttle(rng.randint(1, 2))
            if "collab" in fault:
                extra = rand_text(rng)
                server.edit_behind(ref.id, extra)
                model[-1] = (model[-1][0], model[-1][1] + extra)
            client.append(ref.id, blocks)
            if model[-1][1] == "":
                model.pop()
            model += [(("HEADING_%d" % b.level) if isinstance(b, Heading) else "NORMAL_TEXT", b.text) for b in blocks] + [("NORMAL_TEXT", "")]
            got = client.read(ref.id)
            assert got == model, "seed %d step %d (%s)" % (seed, step, fault)
            doc = client.get(ref.id)
            assert end_index(doc) - 1 == u16len(full_text(doc))
            server.lose_answers = 0
