"""How many billable segments a text is, and how to cut it.

A tenant is charged per segment, a carrier limits per segment, and a 10DLC daily cap is counted in segments, so one function decides the number
and everything else asks it. The rules are the GSM 03.38 and UCS-2 ones every carrier uses:

  * A text that fits the GSM 7 bit alphabet is one segment up to 160 septets and 153 septets per segment once it is joined.
  * One character outside it (an emoji, a curly quote, a letter with an accent that GSM lacks) turns the WHOLE text into UCS-2: 70 code units
    for one segment, 67 per segment once joined, and an emoji costs two units.
  * A character from the GSM extension table (a curly brace, a euro sign, a square bracket) costs two septets, and a pair is never split
    across two segments.
"""
from __future__ import annotations

from dataclasses import dataclass

GSM_ESCAPE = "\x1b"
#: The GSM 03.38 default alphabet, position = code. Index 27 is the escape into the extension table.
GSM7_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅå"
    "Δ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ"
    " !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§"
    "¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
#: Characters reached through the escape, with the code that follows it.
GSM7_EXTENSION = {"\f": 0x0A, "^": 0x14, "{": 0x28, "}": 0x29, "\\": 0x2F, "[": 0x3C, "~": 0x3D, "]": 0x3E, "|": 0x40, "€": 0x65}

SINGLE_GSM, JOINED_GSM = 160, 153
SINGLE_UCS2, JOINED_UCS2 = 70, 67

_BASIC_CODE = {ch: i for i, ch in enumerate(GSM7_BASIC) if ch != GSM_ESCAPE}


@dataclass(frozen=True)
class Segments:
    """`encoding` is 'gsm7' or 'ucs2'; `parts` are the text pieces to send, one per segment, in order."""
    encoding: str
    units: int
    parts: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.parts)


def is_gsm7(text: str) -> bool:
    return all(ch in _BASIC_CODE or ch in GSM7_EXTENSION for ch in text)


def _width_gsm(ch: str) -> int:
    return 1 if ch in _BASIC_CODE else 2


def _width_ucs2(ch: str) -> int:
    return 2 if ord(ch) > 0xFFFF else 1


def split(text: str) -> Segments:
    """Cut `text` into segments. An empty text is refused: a carrier rejects it and a tenant should not be charged for it."""
    if not isinstance(text, str) or text == "":
        raise ValueError("a message needs text")
    gsm = is_gsm7(text)
    width, single, joined = (_width_gsm, SINGLE_GSM, JOINED_GSM) if gsm else (_width_ucs2, SINGLE_UCS2, JOINED_UCS2)
    units = sum(width(ch) for ch in text)
    if units <= single:
        return Segments("gsm7" if gsm else "ucs2", units, (text,))
    parts: list[str] = []
    current: list[str] = []
    used = 0
    for ch in text:
        w = width(ch)
        if used + w > joined:
            parts.append("".join(current))
            current, used = [], 0
        current.append(ch)
        used += w
    parts.append("".join(current))
    return Segments("gsm7" if gsm else "ucs2", units, tuple(parts))


def count(text: str) -> int:
    """The number of billable segments."""
    return split(text).count


def encode_gsm7(text: str) -> bytes:
    """The text as one octet per septet (the form most SMSCs expect for data_coding 0), extension characters as escape plus code."""
    out = bytearray()
    for ch in text:
        if ch in _BASIC_CODE:
            out.append(_BASIC_CODE[ch])
        elif ch in GSM7_EXTENSION:
            out.extend((0x1B, GSM7_EXTENSION[ch]))
        else:
            raise ValueError("character %r is not in the GSM 7 bit alphabet" % ch)
    return bytes(out)


def decode_gsm7(data: bytes) -> str:
    reverse_ext = {code: ch for ch, code in GSM7_EXTENSION.items()}
    out: list[str] = []
    it = iter(data)
    for b in it:
        if b == 0x1B:
            code = next(it, None)
            if code is None or code not in reverse_ext:
                raise ValueError("an escape with no valid extension code")
            out.append(reverse_ext[code])
        elif b < 128 and GSM7_BASIC[b] != GSM_ESCAPE:
            out.append(GSM7_BASIC[b])
        else:
            raise ValueError("byte 0x%02x is not a GSM 7 bit code" % b)
    return "".join(out)
