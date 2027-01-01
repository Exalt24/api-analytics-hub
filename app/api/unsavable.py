"""A NUL character is refused before anything reads it.

PostgreSQL cannot store one in text or jsonb, so a request that carries one would fail with a 500 at whichever insert met it first, after anything done on the
way there (a code traded, a campaign made at a vendor). It is checked once, ahead of every route: the address, and a JSON or form body's every string. Nothing
is changed on the way through, so a signed webhook body still verifies.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qsl

from starlette.responses import JSONResponse

REFUSAL = "What was sent holds a character that cannot be saved. Type that box again instead of pasting it, then send it."
#: Above the largest body any route takes, which is a base64 document. A larger one is refused by its route, unread here.
LARGEST = 10 * 1024 * 1024


def _holds_nul(value: Any) -> bool:
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, str):
            if "\x00" in item:
                return True
        elif isinstance(item, dict):
            waiting.extend(item.keys())
            waiting.extend(item.values())
        elif isinstance(item, list):
            waiting.extend(item)
    return False


def _in_body(body: bytes, content_type: str) -> bool:
    # a JSON string can only hold one as the escape, so a body without it is not parsed a second time
    if "x-www-form-urlencoded" in content_type:
        return b"%00" in body and any("\x00" in part for pair in parse_qsl(body.decode("latin-1"), keep_blank_values=True) for part in pair)
    if b"\\u0000" not in body:
        return False
    try:
        return _holds_nul(json.loads(body))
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
        if not refused and scope["method"] in ("POST", "PUT", "PATCH") and not (declared.isdigit() and int(declared) > LARGEST):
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
