"""What a person pasted, without the marks they cannot see.

A key or a name copied from a chat or a document can carry a zero width space or a direction mark. It looks right on screen and is not what was meant.
"""
from __future__ import annotations

import unicodedata


def pasted(value: object) -> str:
    """The text with invisible format and control characters taken out and its ends trimmed. Ordinary spaces and line ends stay."""
    return "".join(c for c in str(value) if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc")).strip()
