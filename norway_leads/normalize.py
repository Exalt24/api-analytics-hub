"""Phone numbers, company names and email addresses in one comparable shape."""
from __future__ import annotations

import re
import unicodedata

#: Norwegian numbers have 8 digits. 4 and 9 are mobile ranges; 2, 3, 5, 6 and 7 are fixed or fixed-like ranges.
MOBILE_FIRST_DIGITS = "49"
LANDLINE_FIRST_DIGITS = "23567"
LEGAL_SUFFIXES = frozenset({"as", "asa", "ans", "da", "nuf", "enk", "sa", "ba", "ks"})

_SPLIT_RE = re.compile(r"[/,;|]|\beller\b|\bog\b", re.I)
_EMAIL_RE = re.compile(r"[^@\s,;<>()]+@[^@\s,;<>()]+\.[a-z]{2,}", re.I)


def phone_digits(raw: str) -> str | None:
    """The 8 national digits of one Norwegian number, or None when it is not one."""
    text = re.sub(r"[\s().\-]", "", raw or "")
    if text.startswith("+47"):
        text = text[3:]
    elif text.startswith("0047"):
        text = text[4:]
    elif len(text) == 10 and text.startswith("47"):
        text = text[2:]
    if not re.fullmatch(r"\d{8}", text) or len(set(text)) == 1:
        return None
    return text


def phone_kind(digits: str) -> str:
    if digits[0] in MOBILE_FIRST_DIGITS:
        return "mobile"
    return "landline" if digits[0] in LANDLINE_FIRST_DIGITS else "other"


def split_phones(*fields: str | None) -> tuple[list[tuple[str, str]], int]:
    """(digits, kind) for every distinct number in the fields, in order, and how many pieces could not be read."""
    found: list[tuple[str, str]] = []
    unreadable = 0
    for field in fields:
        for piece in _SPLIT_RE.split(field or ""):
            if not piece.strip():
                continue
            digits = phone_digits(piece)
            if digits is None:
                unreadable += 1
            elif all(digits != known for known, _ in found):
                found.append((digits, phone_kind(digits)))
    return found, unreadable


def name_key(name: str | None) -> str:
    """A company name without case, punctuation or legal form. The Norwegian letters stay: 'Bo' and 'Bø' are different names."""
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", name or "").casefold())
    while len(words) > 1 and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def email_address(raw: str | None) -> str:
    """The first address in the field, lower case, or an empty string."""
    match = _EMAIL_RE.search(raw or "")
    return match.group(0).lower().rstrip(".") if match else ""
