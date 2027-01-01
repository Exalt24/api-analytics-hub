"""A Google Docs client: create a document, append a heading and text with `batchUpdate` (the index arithmetic done once, in UTF-16 code units, and every write guarded by the revision it read), read the
document back, export it to PDF through Drive, and move it to the Drive trash.

Written from the pages saved in docs/vendor-contract/google (read 2026-12-10; the sources page is docs/COMMERCE_TOOLS_SOURCES.md). What they say, and what this does about it:
  * `documents.create` takes a `title` and answers the document. `documents.get` answers it with `body.content`, a list of structural elements each with `startIndex` and `endIndex`; a paragraph's
    `elements[].textRun.content` ends the paragraph with a newline. "Indexes are measured in UTF-16 code units": an emoji is two. So every length here is `u16len`, never `len`.
  * `documents.batchUpdate`: "the updates in your request are guaranteed to be applied together atomically", replies match the requests 1:1. `writeControl.requiredRevisionId`: "If this is not the latest
    revision of the document, the request is not processed and returns a 400 bad request error"; the response's `writeControl.requiredRevisionId` is the revision after the write. Every append here sends it.
  * Insert, delete and move text: an insertion shifts every later index, so "write backwards": "do the insertion at the highest-numbered index first, working your way towards the beginning". `insert_many`
    does that (and keeps the order of two inserts at the same index).
  * `drive.files.export` with `mimeType=application/pdf` answers the bytes; "the exported content is limited to 10 MB". `drive.files.update` changes a file; `{"trashed": true}` moves it to the trash.
  * UNSTATED by the saved pages: the text of the 400 for a stale revision or a bad index (so a 400 on a guarded write is told apart by READING the document again, never by its words); what a document with
    no text holds beyond one empty paragraph (the live read in docs/test-runs/2026-12-10-google-docs-live.txt shows it); how an inserted newline styles the paragraphs it makes (every appended paragraph here is
    given its style explicitly, so it does not matter); the 403 reason for an over-limit export (matched on "too large" in its message); the `files.get` fields used to read `trashed` back.

A lost answer to an append is settled by reading: the document is read again, and if its text is exactly what the append would have produced the append counts as done; if the revision moved and the text is
not that, the plan is made again from the new text (a collaborator wrote in between). A lost answer to `create` is not settled here (the title is not unique, and listing is not among the saved pages):
it raises OutcomeUnknown and the caller looks in Drive.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

import httpx

from . import http
from .errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, UnreadableAnswer

DOCS_URL = "https://docs.googleapis.com/v1"
DRIVE_URL = "https://www.googleapis.com/drive/v3"
PDF = "application/pdf"
EXPORT_LIMIT = 10 * 1000 * 1000  #: "limited to 10 MB"


class ExportTooLarge(OrchestrationError):
    """The document is over the 10 MB Drive will export."""


class WriteConflict(OrchestrationError):
    """The document kept changing under the append (or a write was refused for a reason other than a stale revision)."""


def u16len(text: str) -> int:
    """The length of `text` in UTF-16 code units, the unit every Docs index is measured in."""
    return len(text.encode("utf-16-le")) // 2


@dataclass(frozen=True)
class Heading:
    text: str
    level: int = 1


@dataclass(frozen=True)
class Paragraph:
    text: str


Block = Heading | Paragraph


@dataclass(frozen=True)
class DocRef:
    id: str
    title: str
    revision: str


@dataclass(frozen=True)
class AppendResult:
    revision: str
    start: int  #: index where the first appended character sits
    end: int  #: index after the last appended newline
    attempts: int


def _style(block: Block) -> str:
    if isinstance(block, Heading):
        if not 1 <= block.level <= 6:
            raise ValueError("a heading level is 1 to 6")
        return "HEADING_%d" % block.level
    return "NORMAL_TEXT"


def _clean(text: str) -> str:
    if not text or text.strip() == "":
        raise ValueError("a block needs text")
    if "\n" in text or "\r" in text or "\x0b" in text:
        raise ValueError("a block is one paragraph: no newline inside it")
    return text


def paragraphs(doc: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(named style, text without its newline) for every paragraph of the body, in order."""
    out: list[tuple[str, str]] = []
    for el in (doc.get("body") or {}).get("content") or []:
        para = el.get("paragraph")
        if para is None:
            continue
        text = "".join((e.get("textRun") or {}).get("content", "") for e in para.get("elements") or [])
        style = (para.get("paragraphStyle") or {}).get("namedStyleType", "NORMAL_TEXT")
        out.append((style, text[:-1] if text.endswith("\n") else text))
    return out


def full_text(doc: Mapping[str, Any]) -> str:
    return "".join((e.get("textRun") or {}).get("content", "") for el in (doc.get("body") or {}).get("content") or [] for e in (el.get("paragraph") or {}).get("elements") or [])


def end_index(doc: Mapping[str, Any]) -> int:
    content = (doc.get("body") or {}).get("content") or []
    if not content or not isinstance(content[-1].get("endIndex"), int):
        raise ApiError(200, ["the document holds no body.content with an endIndex"])
    return content[-1]["endIndex"]


def plan_append(doc: Mapping[str, Any], blocks: Iterable[Block]) -> tuple[list[dict[str, Any]], str, int, int]:
    """The batchUpdate requests that append `blocks`, the text the whole document will then hold, and the start and end index of the appended text.

    The body always ends in one newline that cannot be deleted; text goes in just before it. When the last paragraph already has text, the first inserted character is a newline that closes it, so the
    block does not run onto it. One insertText carries every block, so no later index depends on an earlier insertion; each block's paragraph is then styled by its own range, and the trailing
    empty paragraph is set back to normal text so it does not inherit a heading.
    """
    blocks = list(blocks)
    if not blocks:
        raise ValueError("nothing to append")
    old = full_text(doc)
    end = end_index(doc)
    at = end - 1
    if u16len(old) != end - 1:
        raise ApiError(200, ["the text of the document (%d units) does not fill its body (end index %d)" % (u16len(old), end)])
    paras = paragraphs(doc)
    prefix = "\n" if paras and paras[-1][1] != "" else ""
    pieces, requests, cursor = [], [], at + len(prefix)
    for block in blocks:
        text = _clean(block.text)
        pieces.append(text + "\n")
        length = u16len(text) + 1
        requests.append({"updateParagraphStyle": {"range": {"startIndex": cursor, "endIndex": cursor + length}, "paragraphStyle": {"namedStyleType": _style(block)}, "fields": "namedStyleType"}})
        cursor += length
    inserted = prefix + "".join(pieces)
    requests.append({"updateParagraphStyle": {"range": {"startIndex": cursor, "endIndex": cursor + 1}, "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}})
    requests.insert(0, {"insertText": {"location": {"index": at}, "text": inserted}})
    new = old[:-1] + inserted + "\n" if old.endswith("\n") else old + inserted
    return requests, new, at, at + u16len(inserted)


def plan_inserts(inserts: Iterable[tuple[int, str]]) -> list[dict[str, Any]]:
    """insertText requests for several (index, text) pairs, every index as it is in the document NOW: highest first, so no insertion moves an index still to be used. Two inserts at one index keep
    the order given (the later one is issued first, because each insertion at an index lands before what is already there)."""
    pairs = list(enumerate(inserts))
    for _, (index, text) in pairs:
        if index < 1 or not text:
            raise ValueError("an insert needs an index of 1 or more and some text")
    ordered = sorted(pairs, key=lambda p: (p[1][0], p[0]), reverse=True)
    return [{"insertText": {"location": {"index": index}, "text": text}} for _, (index, text) in ordered]


class GoogleDocsClient:
    def __init__(self, access_token: str, *, docs_url: str = DOCS_URL, drive_url: str = DRIVE_URL, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4, max_wait: float = 60.0, timeout: float = 60.0):
        if not access_token:
            raise ValueError("a Google access token is required")
        self._token = access_token
        self._docs, self._drive = docs_url.rstrip("/"), drive_url.rstrip("/")
        self._client = httpx.Client(transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait

    def __repr__(self) -> str:  # never shows the token
        return "GoogleDocsClient(docs=%s)" % self._docs

    def close(self) -> None:
        self._client.close()

    def _send(self, method: str, url: str, *, idempotent: bool, **kwargs: Any) -> httpx.Response:
        return http.send(self._client, method, url, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, idempotent=idempotent,
                         headers={"Authorization": "Bearer " + self._token}, **kwargs)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return body

    # -- documents
    def create(self, title: str) -> DocRef:
        if not title.strip():
            raise ValueError("a document needs a title")
        body = self._json(self._send("POST", self._docs + "/documents", idempotent=False, json={"title": title}))
        if not body.get("documentId"):
            raise ApiError(200, ["the answer holds no documentId"])
        return DocRef(str(body["documentId"]), str(body.get("title", title)), str(body.get("revisionId", "")))

    def get(self, doc_id: str) -> dict[str, Any]:
        return self._json(self._send("GET", "%s/documents/%s" % (self._docs, doc_id), idempotent=True))

    def read(self, doc_id: str) -> list[tuple[str, str]]:
        return paragraphs(self.get(doc_id))

    def _batch(self, doc_id: str, requests: list[dict[str, Any]], revision: str | None) -> dict[str, Any]:
        payload: dict[str, Any] = {"requests": requests}
        if revision:
            payload["writeControl"] = {"requiredRevisionId": revision}
        body = self._json(self._send("POST", "%s/documents/%s:batchUpdate" % (self._docs, doc_id), idempotent=False, json=payload))
        replies = body.get("replies")
        if isinstance(replies, list) and len(replies) != len(requests):
            raise ApiError(200, ["%d replies for %d requests" % (len(replies), len(requests))])
        return body

    def append(self, doc_id: str, blocks: Iterable[Block], *, max_attempts: int = 3) -> AppendResult:
        """Append headings and paragraphs to the end, once. Each attempt reads the document, plans against that text and writes with the revision it read."""
        blocks = list(blocks)
        if not blocks:
            raise ValueError("nothing to append")
        for block in blocks:  # refused before any request is made
            _clean(block.text)
            _style(block)
        for attempt in range(1, max_attempts + 1):
            doc = self.get(doc_id)
            revision = str(doc.get("revisionId") or "")
            requests, expected, start, end = plan_append(doc, blocks)
            try:
                body = self._batch(doc_id, requests, revision or None)
            except (OutcomeUnknown, ApiError) as err:
                if isinstance(err, AuthError) or (isinstance(err, ApiError) and not isinstance(err, OutcomeUnknown) and err.status != 400):
                    raise
                after = self.get(doc_id)  # a lost answer or a 400: LOOK before doing anything else
                if full_text(after) == expected and [p for p in paragraphs(after)][-len(blocks) - 1:-1] == [(_style(b), b.text) for b in blocks]:
                    return AppendResult(str(after.get("revisionId") or ""), start, end, attempt)
                if str(after.get("revisionId") or "") == revision and not isinstance(err, OutcomeUnknown):
                    raise  # nothing changed and the write was refused: a real error, not a stale revision
                continue  # a write that did not land (the revision is the one it was guarded by) is made again; a moved document is planned again from what it holds now
            wc = body.get("writeControl") or {}
            return AppendResult(str(wc.get("requiredRevisionId") or ""), start, end, attempt)
        raise WriteConflict("the document changed under the append %d times" % max_attempts)

    def insert_many(self, doc_id: str, inserts: Iterable[tuple[int, str]]) -> str:
        """Insert text at several indexes of the document as it is now (highest first), against the revision just read. Returns the new revision."""
        doc = self.get(doc_id)
        body = self._batch(doc_id, plan_inserts(inserts), str(doc.get("revisionId") or "") or None)
        return str((body.get("writeControl") or {}).get("requiredRevisionId") or "")

    # -- drive
    def export_pdf(self, doc_id: str) -> bytes:
        try:
            response = self._send("GET", "%s/files/%s/export" % (self._drive, doc_id), idempotent=True, params={"mimeType": PDF})
        except AuthError as err:
            if "too large" in " ".join(err.messages).lower():
                raise ExportTooLarge("the document is over the 10 MB Drive exports") from err
            raise
        data = response.content
        if not data.startswith(b"%PDF-"):
            raise ApiError(response.status_code, ["the exported bytes are not a PDF"])
        if len(data) > EXPORT_LIMIT:
            raise ExportTooLarge("the export is %d bytes, over the 10 MB the vendor documents" % len(data))
        return data

    def trash(self, doc_id: str) -> bool:
        """Move the file to the Drive trash and read `trashed` back; True when it is there."""
        self._send("PATCH", "%s/files/%s" % (self._drive, doc_id), idempotent=True, json={"trashed": True})
        state = self._json(self._send("GET", "%s/files/%s" % (self._drive, doc_id), idempotent=True, params={"fields": "id,name,trashed"}))
        return state.get("trashed") is True
