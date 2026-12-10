"""A stand-in for the Google Docs and Drive calls `app/orchestration/google_docs.py` makes, written from the pages saved in docs/vendor-contract/google (read 2026-12-10). It is not Google.

It keeps each document as a list of paragraphs (a named style and its text) and answers the same shapes the pages show: `POST /v1/documents` (a title), `GET /v1/documents/{id}` (a `body.content` of
structural elements with `startIndex` and `endIndex`, a first `sectionBreak` at index 0, paragraphs from index 1, every paragraph ended by a newline, a `revisionId`), `POST /v1/documents/{id}:batchUpdate`
(`insertText`, `updateParagraphStyle`, `deleteContentRange`; applied together or not at all; `replies` one to one; `writeControl.requiredRevisionId` checked and returned), and the Drive routes
`GET /drive/v3/files/{id}/export?mimeType=application/pdf`, `PATCH /drive/v3/files/{id}` (`trashed`) and `GET /drive/v3/files/{id}?fields=..`. Indexes are UTF-16 code units, an insertion inside a
surrogate pair is refused, and an insertion shifts every later index, so a test that gets the arithmetic wrong sees wrong text.

INVENTED by this stand-in, because the saved pages do not say: the text and the `status` of every 400, that a stale `requiredRevisionId` is a 400 (the page says so; the words are invented), that an
inserted newline gives both halves the style of the paragraph it was typed in, that an insertion index above the end index minus one is a 400, the revision id format, the bytes of the PDF (a header and the
text), a 403 with the words "too large" for an over-limit export, and that a trashed file is still readable by `files.get`.
`lose_answers` applies the next n batchUpdates and drops their answer; `edit_behind(doc_id, text)` makes a collaborator write at the end before the next batchUpdate arrives.
"""
from __future__ import annotations

import copy
import itertools
import re
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-google-token"


def u16len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _units(text: str) -> bytes:
    return text.encode("utf-16-le")


def _text(units: bytes) -> str:
    return units.decode("utf-16-le", errors="strict")


class Doc:
    def __init__(self, doc_id: str, title: str, rev: int):
        self.id, self.title, self.rev = doc_id, title, rev
        self.paras: list[list[str]] = [["NORMAL_TEXT", ""]]  #: [style, text without its newline]
        self.trashed = False

    def render(self) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"endIndex": 1, "sectionBreak": {"sectionStyle": {}}}]
        at = 1
        for style, text in self.paras:
            end = at + u16len(text) + 1
            content.append({"startIndex": at, "endIndex": end, "paragraph": {"elements": [{"startIndex": at, "endIndex": end, "textRun": {"content": text + "\n", "textStyle": {}}}],
                                                                                "paragraphStyle": {"namedStyleType": style}}})
            at = end
        return {"documentId": self.id, "title": self.title, "revisionId": "rev%d" % self.rev, "body": {"content": content}, "documentStyle": {}}

    def total_end(self) -> int:
        return 1 + sum(u16len(t) + 1 for _, t in self.paras)

    def locate(self, index: int) -> tuple[int, int]:
        """(paragraph number, offset in code units) for an insertion index: the newline's own index is the end of its paragraph."""
        at = 1
        for i, (_, text) in enumerate(self.paras):
            size = u16len(text)
            if index <= at + size:
                return i, index - at
            at += size + 1
        raise ValueError("index past the body")


class FakeGoogleDocs(FakeHTTP):
    def __init__(self, token: str = TOKEN):
        super().__init__()
        self.token = token
        self.docs: dict[str, Doc] = {}
        self._ids = itertools.count(1)
        self._rev = itertools.count(2)
        self.lose_answers = 0
        self.batches = 0
        self.export_size: int | None = None
        self._behind: list[tuple[str, str]] = []
        self._throttle = 0

    def throttle(self, times: int = 1) -> None:
        self._throttle += times

    def edit_behind(self, doc_id: str, text: str) -> None:
        self._behind.append((doc_id, text))

    def _collaborator(self, doc: Doc, text: str) -> None:
        last = doc.paras[-1]
        last[1] += text
        doc.rev = next(self._rev)

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and result[0] == 200 and seen.path.endswith(":batchUpdate"):
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    @staticmethod
    def _bad(message: str, code: int = 400, status: str = "INVALID_ARGUMENT") -> Answer:
        return code, {}, {"error": {"code": code, "message": message, "status": status}}

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Bearer " + self.token:
            return self._bad("Request had invalid authentication credentials.", 401, "UNAUTHENTICATED")
        if self._throttle:
            self._throttle -= 1
            return 429, {}, {"error": {"code": 429, "message": "Quota exceeded for quota metric 'Write requests'", "status": "RESOURCE_EXHAUSTED"}}
        path = seen.path
        if path == "/v1/documents" and seen.method == "POST":
            import json
            title = (json.loads(seen.body or b"{}") or {}).get("title", "")
            doc_id = "doc%04d" % next(self._ids)
            self.docs[doc_id] = Doc(doc_id, title, next(self._rev))
            return 200, {}, self.docs[doc_id].render()
        m = re.fullmatch(r"/v1/documents/([^/:]+)(:batchUpdate)?", path)
        if m:
            doc = self.docs.get(m.group(1))
            if doc is None:
                return self._bad("Requested entity was not found.", 404, "NOT_FOUND")
            if m.group(2):
                return self._batch(doc, seen)
            return 200, {}, doc.render()
        m = re.fullmatch(r"/drive/v3/files/([^/]+)(/export)?", path)
        if m:
            doc = self.docs.get(m.group(1))
            if doc is None:
                return self._bad("File not found: %s." % m.group(1), 404, "NOT_FOUND")
            if m.group(2):
                if seen.query.get("mimeType") != "application/pdf":
                    return self._bad("Export format not supported.", 400)
                if self.export_size is not None:
                    return 403, {}, {"error": {"code": 403, "message": "This file is too large to be exported.", "status": "PERMISSION_DENIED"}}
                body = "\n".join(t for _, t in doc.paras)
                return 200, {"Content-Type": "application/pdf"}, b"%PDF-1.4\n" + body.encode("utf-8") + b"\n%%EOF"
            if seen.method == "PATCH":
                import json
                doc.trashed = bool((json.loads(seen.body or b"{}") or {}).get("trashed"))
                return 200, {}, {"id": doc.id, "name": doc.title}
            return 200, {}, {"id": doc.id, "name": doc.title, "trashed": doc.trashed}
        return self._bad("not found", 404, "NOT_FOUND")

    # -- batchUpdate
    def _batch(self, doc: Doc, seen: Seen) -> Answer:
        import json
        self.batches += 1
        for target, text in [b for b in self._behind if b[0] == doc.id]:
            self._collaborator(doc, text)
        self._behind = [b for b in self._behind if b[0] != doc.id]
        try:
            payload = json.loads(seen.body.decode("utf-8"))
        except ValueError:
            return self._bad("Invalid JSON payload received.")
        required = (payload.get("writeControl") or {}).get("requiredRevisionId")
        if required is not None and required != "rev%d" % doc.rev:
            return self._bad("The requested revision ID %s is not the latest revision of the document." % required)
        work = copy.deepcopy(doc.paras)
        replies: list[dict[str, Any]] = []
        for i, req in enumerate(payload.get("requests") or []):
            kinds = [k for k in req if k in ("insertText", "updateParagraphStyle", "deleteContentRange")]
            if len(kinds) != 1:
                return self._bad("Invalid requests[%d]: unknown or missing request." % i)
            err = getattr(self, "_" + kinds[0])(work, req[kinds[0]], i)
            if err:
                return self._bad(err)
            replies.append({})
        doc.paras = work
        doc.rev = next(self._rev)
        return 200, {}, {"documentId": doc.id, "replies": replies, "writeControl": {"requiredRevisionId": "rev%d" % doc.rev}}

    @staticmethod
    def _end(paras: list[list[str]]) -> int:
        return 1 + sum(u16len(t) + 1 for _, t in paras)

    def _locate(self, paras: list[list[str]], index: int) -> tuple[int, int]:
        at = 1
        for i, (_, text) in enumerate(paras):
            size = u16len(text)
            if index <= at + size:
                return i, index - at
            at += size + 1
        raise ValueError

    def _insertText(self, paras: list[list[str]], r: dict[str, Any], i: int) -> str | None:
        index, text = (r.get("location") or {}).get("index"), r.get("text")
        if not isinstance(index, int) or not isinstance(text, str) or text == "":
            return "Invalid requests[%d].insertText: a location index and text are required." % i
        if index < 1 or index > self._end(paras) - 1:
            return "Invalid requests[%d].insertText: Index %s must be at least 1 and less than the end index of the body, %d." % (i, index, self._end(paras))
        n, off = self._locate(paras, index)
        raw = _units(paras[n][1])
        if off * 2 > len(raw):
            return "Invalid requests[%d].insertText: index." % i
        try:
            head, tail = _text(raw[:off * 2]), _text(raw[off * 2:])
        except UnicodeDecodeError:
            return "Invalid requests[%d].insertText: Index %d is in the middle of a surrogate pair." % (i, index)
        style = paras[n][0]
        parts = text.split("\n")
        rows = [[style, head + parts[0]]] + [[style, p] for p in parts[1:]]
        rows[-1][1] += tail
        paras[n:n + 1] = rows
        return None

    def _updateParagraphStyle(self, paras: list[list[str]], r: dict[str, Any], i: int) -> str | None:
        rng = r.get("range") or {}
        s, e = rng.get("startIndex"), rng.get("endIndex")
        style = (r.get("paragraphStyle") or {}).get("namedStyleType")
        if not (isinstance(s, int) and isinstance(e, int)) or s < 1 or e <= s or e > self._end(paras):
            return "Invalid requests[%d].updateParagraphStyle: the range %s to %s is outside the body." % (i, s, e)
        if r.get("fields") != "namedStyleType" or not isinstance(style, str):
            return "Invalid requests[%d].updateParagraphStyle: fields must name namedStyleType and a style is required." % i
        at = 1
        for p in paras:
            end = at + u16len(p[1]) + 1
            if at < e and end > s:
                p[0] = style
            at = end
        return None

    def _deleteContentRange(self, paras: list[list[str]], r: dict[str, Any], i: int) -> str | None:
        rng = r.get("range") or {}
        s, e = rng.get("startIndex"), rng.get("endIndex")
        if not (isinstance(s, int) and isinstance(e, int)) or s < 1 or e <= s or e > self._end(paras) - 1:
            return "Invalid requests[%d].deleteContentRange: the range cannot include the final newline." % i
        flat = "\n".join(p[1] for p in paras)
        raw = _units(flat)
        try:
            out = _text(raw[:(s - 1) * 2]) + _text(raw[(e - 1) * 2:])
        except UnicodeDecodeError:
            return "Invalid requests[%d].deleteContentRange: the range splits a surrogate pair." % i
        styles = [p[0] for p in paras]
        lines = out.split("\n")
        paras[:] = [[styles[min(k, len(styles) - 1)], t] for k, t in enumerate(lines)]
        return None
