"""What a post or a reply may not be: too long, carrying contact details, or too close to a post already written.

Google's posts policy says it may remove posts with unverified contact information (phone numbers, email addresses, social media handles), and its
repetitive content rule covers "identical or similar content added multiple times by one or more accounts", so the near duplicate check runs
across every business held, with business names and towns taken out first. Refusing web links and the 1500 character cap are this module's own
choices (the pages read give no length for a post).
"""
from __future__ import annotations

import re
from typing import Iterable

from app.support.google_reviews import MAX_REPLY_BYTES

MAX_POST_CHARS = 1500
#: Share of word pairs two texts may have in common before the second is refused. This module's own figure; Google publishes none.
SIMILARITY_LIMIT = 0.5

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.\w+")
_HANDLE = re.compile(r"(?<![\w.])@\w{2,}")
_LINK = re.compile(r"https?://|\bwww\.", re.IGNORECASE)
#: Dates and opening hours, taken out before looking for a phone number.
_DATE_OR_HOURS = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[.-]\d{1,2}[.-]\d{4}|\d{1,2}[.:]\d{2}\s?-\s?\d{1,2}[.:]\d{2})\b")
_PHONE = re.compile(r"\+?\(?\d(?:[\s().-]{0,2}\d){6,}")
_CALENDAR = frozenset("monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september "
                      "october november december today tomorrow".split())


def contact_details(text: str) -> list[str]:
    found = []
    if _EMAIL.search(text):
        found.append("an email address")
    elif _HANDLE.search(text):
        found.append("a social media handle")
    if _LINK.search(text):
        found.append("a web link")
    if _PHONE.search(_DATE_OR_HOURS.sub(" ", text)):
        found.append("a phone number")
    return found


def post_problems(text: str) -> list[str]:
    if not text.strip():
        return ["the text is empty"]
    problems = ["the text holds %s" % what for what in contact_details(text)]
    if len(text) > MAX_POST_CHARS:
        problems.append("the text is longer than %d characters" % MAX_POST_CHARS)
    return problems


def reply_problems(text: str) -> list[str]:
    if not text.strip():
        return ["the reply is empty"]
    problems = ["the reply holds %s" % what for what in contact_details(text)]
    if len(text.encode("utf-8")) > MAX_REPLY_BYTES:
        problems.append("the reply is longer than %d bytes" % MAX_REPLY_BYTES)
    return problems


def same_text(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _words(text: str, ignore: Iterable[str]) -> list[str]:
    low = text.casefold()
    for term in sorted((t.casefold() for t in ignore if t), key=len, reverse=True):
        low = low.replace(term, " ")
    return [w for w in re.findall(r"[^\W\d_]+", low) if w not in _CALENDAR]


def similarity(a: str, b: str, ignore: Iterable[str] = ()) -> float:
    """0.0 to 1.0: the share of adjacent word pairs the two have in common (Jaccard). Numbers, day and month names and `ignore` terms are dropped first."""
    ignore = tuple(ignore)
    left, right = _words(a, ignore), _words(b, ignore)
    if left == right:
        return 1.0
    pairs_a = set(zip(left, left[1:])) or set(left)
    pairs_b = set(zip(right, right[1:])) or set(right)
    union = pairs_a | pairs_b
    return len(pairs_a & pairs_b) / len(union) if union else 0.0


def too_close(text: str, others: Iterable[str], ignore: Iterable[str] = ()) -> str | None:
    """The first of `others` that `text` is a near duplicate of, or None."""
    ignore = tuple(ignore)
    for other in others:
        if similarity(text, other, ignore) >= SIMILARITY_LIMIT:
            return other
    return None
