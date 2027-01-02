"""Meta's words are followed by a sentence of ours, so they end their own."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.automations.ads import _meta  # noqa: E402


def test_words_with_no_full_stop_are_given_one():
    assert _meta("HTTP 400: Unsupported request") == "Unsupported request."
    assert _meta("HTTP 400: Unsupported request.") == "Unsupported request."
    assert _meta("HTTP 190: Invalid OAuth access token") == "Invalid OAuth access token. Replace the access token under Connected tools."
