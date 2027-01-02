"""A refusal that says which boxes of a form it is about, so the page marks the right one and no other.

The page cannot tell from the sentence alone: a guess marks a box that was right, and the person retypes it. The server knows which field it turned
down, so it says so beside the sentence, as `fields`.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

#: a platform's words about what a key may do, which is not the key being wrong
_ALLOWED = re.compile(r"no access|not allowed|permission", re.IGNORECASE)


class Refused(HTTPException):
    def __init__(self, detail: str, fields: Iterable[str] = ()):
        super().__init__(422, detail)
        self.fields = list(fields)


def named(message: str, fields) -> list[str]:
    """The fields the sentence names, by key or by the label on the form, in the order it names them."""
    found: dict[str, int] = {}
    for field in fields:
        for words, flags in ((field.key, 0), (field.label, re.IGNORECASE)):
            hit = re.search(r"(?<!\w)%s(?!\w)" % re.escape(words), message, flags)
            if hit:
                found[field.key] = min(hit.start(), found.get(field.key, hit.start()))
    return sorted(found, key=found.__getitem__)


def in_words(message: str, fields) -> str:
    """The sentence with a field's internal name (`base_url`) replaced by the label on the form."""
    for field in fields:
        if "_" in field.key:
            message = re.sub(r"(?<!\w)%s(?!\w)" % re.escape(field.key), lambda _: field.label, message)
    return message


def turned_down(message: str, fields, values: Mapping[str, str], *, credential: bool) -> list[str]:
    """The fields behind a refusal in a platform's own words. Those it names, else those whose typed value it quotes back; else, where it refused the
    credential itself, the secrets that were typed. Otherwise none."""
    told = named(message, fields) or [f.key for f in fields if not f.secret and len(values.get(f.key, "")) > 3 and values[f.key] in message]
    if told or not credential or _ALLOWED.search(message):
        return told
    return [f.key for f in fields if f.secret and values.get(f.key)]


async def answer(request: Request, exc: Refused) -> JSONResponse:
    return JSONResponse({"detail": exc.detail, "fields": exc.fields}, status_code=exc.status_code)
