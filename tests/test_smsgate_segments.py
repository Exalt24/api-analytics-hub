"""Segment counting and cutting: the number a tenant is billed for and a carrier limits. Examples first, then a seeded property run over random texts."""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.smsgate import segments  # noqa: E402

EMOJI = "\U0001F600"


def test_the_gsm_alphabet_has_128_codes_and_one_escape():
    assert len(segments.GSM7_BASIC) == 128
    assert segments.GSM7_BASIC.count(segments.GSM_ESCAPE) == 1


def test_160_gsm_characters_are_one_segment_and_161_are_two():
    assert segments.count("a" * 160) == 1
    assert segments.count("a" * 161) == 2


def test_a_joined_gsm_message_holds_153_per_segment():
    assert segments.count("a" * 306) == 2
    assert segments.count("a" * 307) == 3


def test_one_emoji_turns_the_whole_text_into_ucs2_with_70_units_per_segment():
    assert segments.split("a" * 68 + EMOJI).encoding == "ucs2"
    assert segments.count("a" * 68 + EMOJI) == 1          # 68 + 2 = 70 units
    assert segments.count("a" * 69 + EMOJI) == 2          # 71 units


def test_a_joined_ucs2_message_holds_67_units_and_never_cuts_an_emoji_in_half():
    seg = segments.split("a" * 66 + EMOJI + "b" * 10)    # 78 units, so it is joined
    assert seg.count == 2
    assert seg.parts == ("a" * 66, EMOJI + "b" * 10)       # the emoji (2 units) would have made 68, so it starts the next part
    for part in seg.parts:
        assert part.encode("utf-16-be").decode("utf-16-be") == part


def test_an_extension_character_costs_two_and_a_pair_is_not_split():
    assert segments.count("{" * 80) == 1                  # 160 septets
    assert segments.count("{" * 81) == 2                  # 162
    seg = segments.split("a" * 152 + "{" + "b" * 10)      # 164 septets, joined: the pair would make 154 in part one, so it moves whole to part two
    assert [len(p) for p in seg.parts] == [152, 11]


def test_a_curly_quote_is_not_gsm_and_switches_the_encoding():
    assert segments.split("it’s fine").encoding == "ucs2"
    assert segments.split("it's fine").encoding == "gsm7"


def test_an_empty_or_non_string_text_is_refused():
    for bad in ("", None, 5):
        with pytest.raises(ValueError):
            segments.split(bad)  # type: ignore[arg-type]


def test_gsm_encoding_round_trips_including_extension_characters():
    text = "Price €5 {ok} [x] ~|^ \\ éü"
    assert segments.decode_gsm7(segments.encode_gsm7(text)) == text
    assert segments.encode_gsm7("€") == b"\x1be"


def test_encoding_a_non_gsm_character_is_refused():
    with pytest.raises(ValueError):
        segments.encode_gsm7("café \U0001F600")


def test_a_lone_escape_byte_is_refused_on_decode():
    with pytest.raises(ValueError):
        segments.decode_gsm7(b"a\x1b")
    with pytest.raises(ValueError):
        segments.decode_gsm7(b"\x80")


ALPHABETS = [
    "abcdefghijklmnopqrstuvwxyz ",
    "abc{}[]~|^\\€ ",
    "abcéüñ ",
    "abc ’“" + EMOJI + "中",
]


@pytest.mark.parametrize("seed", range(40))
def test_property_cut_parts_rejoin_fit_their_limit_and_are_minimal_in_count(seed):
    rng = random.Random(seed)
    for _ in range(25):
        alphabet = rng.choice(ALPHABETS)
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 700)))
        seg = segments.split(text)
        assert "".join(seg.parts) == text
        gsm = segments.is_gsm7(text)
        assert seg.encoding == ("gsm7" if gsm else "ucs2")
        width = segments._width_gsm if gsm else segments._width_ucs2
        single, joined = (160, 153) if gsm else (70, 67)
        limit = single if seg.count == 1 else joined
        for part in seg.parts:
            assert part and sum(width(c) for c in part) <= limit
        assert seg.units == sum(width(c) for c in text)
        assert seg.count >= math.ceil(seg.units / joined) or seg.count == 1
        if seg.units <= single:
            assert seg.count == 1
        # greedy is minimal: every part but the last is as full as it can be before the next character would overflow
        for part, nxt in zip(seg.parts, seg.parts[1:]):
            assert sum(width(c) for c in part) + width(nxt[0]) > joined
        if gsm:
            assert segments.decode_gsm7(segments.encode_gsm7(text)) == text
