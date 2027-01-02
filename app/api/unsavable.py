"""A NUL character, or half of a surrogate pair, is refused before anything reads it.

PostgreSQL cannot store a NUL in text or jsonb, and half a pair (what is left of an emoji cut in two) cannot be written as UTF-8 at all, so a request that
carries either would fail with a 500 at whichever insert or answer met it first, after anything done on the way there (a code traded, a campaign made at a
vendor). It is checked once, ahead of every route: the address, and a JSON or form body's every string. Nothing is changed on the way through, so a signed
webhook body still verifies.

The event collector's body is the one exception: it refuses one event at a time and answers with the header a shop page needs to read it (app/events/model.py).
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl

from starlette.responses import JSONResponse

REFUSAL = "What was sent holds a character that cannot be saved. Type that box again instead of pasting it, then send it."
#: Above the largest body any route takes, which is a base64 document. A larger one is refused by its route, unread here.
LARGEST = 10 * 1024 * 1024
#: The route whose body is checked event by event.
CHECKS_ITSELF = "/api/events"
#: How a JSON body can spell one: either as its escape, or for half a pair also as its three raw bytes. A body with neither is not parsed a second time.
SPELLED = re.compile(rb"\\u(?:0000|[dD][89a-fA-F])|\xed[\xa0-\xbf]")


def _cannot_be_saved(text: str) -> bool:
    if "\x00" in text:
        return True
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def holds_unsavable(value: Any) -> bool:
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str):
            if _cannot_be_saved(item):
                return True
        elif isinstance(item, dict):
            waiting.extend(item.keys())
            waiting.extend(item.values())
        elif isinstance(item, list):
            waiting.extend(item)
    return False


def _in_body(body: bytes, content_type: str) -> bool:
    if "x-www-form-urlencoded" in content_type:
        return b"%00" in body and any("\x00" in part for pair in parse_qsl(body.decode("latin-1"), keep_blank_values=True) for part in pair)
    if not SPELLED.search(body):
        return False
    try:
        return holds_unsavable(json.loads(body))
    except (ValueError, RecursionError):
        return False  # not JSON: its route says so


class RefuseUnsavable:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length", b"")
        refused = "\x00" in scope["path"] or b"%00" in scope.get("query_string", b"")
        if not refused and scope["method"] in ("POST", "PUT", "PATCH") and scope["path"] != CHECKS_ITSELF and not (declared.isdigit() and int(declared) > LARGEST):
            read: list = []
            size, more = 0, True
            while more and size <= LARGEST:
                message = await receive()
                read.append(message)
                size += len(message.get("body", b""))
                more = message["type"] == "http.request" and message.get("more_body", False)
            if size <= LARGEST:
                refused = _in_body(b"".join(m.get("body", b"") for m in read), headers.get(b"content-type", b"").decode("latin-1"))
            receive = _again(read, receive)
        if refused:
            return await JSONResponse(status_code=422, content={"detail": REFUSAL})(scope, receive, send)
        return await self.app(scope, receive, send)


def _again(read: list, receive):
    """The messages already taken, then whatever comes after them."""
    held = iter(read)

    async def replay():
        return next(held, None) or await receive()

    return replay
