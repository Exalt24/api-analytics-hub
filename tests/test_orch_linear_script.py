"""scripts/linear_live_check.py run end to end against the stand-in Linear, which delivers its own signed webhook events (auto_deliver), so the same ten steps the real run records are replayed
offline: the receiver behind a loopback address, a forged, an old and a repeated delivery, a lost ledger, a reopen, and the webhook deleted at the end."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import linear_live_check  # noqa: E402
from app.connectors.linear_fake import FakeLinear, KEY  # noqa: E402
from app.orchestration.linear import LinearClient  # noqa: E402


def play(server: FakeLinear, team: str = "ORC"):
    lines: list[str] = []
    client = LinearClient(KEY, server.url + "/graphql", sleep=lambda s: None)
    ok = linear_live_check.run(client, team, None, 0, ":memory:", lines.append, wait_seconds=15.0)
    return ok, lines


def test_the_whole_live_run_replays_against_the_stand_in_and_every_step_behaves():
    with FakeLinear(auto_deliver=True) as server:
        ok, lines = play(server)
        text = "\n".join(lines)
        assert ok, text
        assert "wrong signature answered 401, a correctly signed body ten minutes old answered 401, a correctly signed fresh body answered 200 and the same delivery id again 200" in text
        assert "reopened" in text and "ledger lost: commented, ref is the same issue: True, issues carrying the label: 1" in text
        assert server.webhooks == {}, "the webhook is deleted at the end"
        assert len(server.issues) == 1 and len(server.labels) == 1


def test_the_record_never_holds_the_key_or_the_signing_secret():
    with FakeLinear(auto_deliver=True) as server:
        _, lines = play(server)
        text = "\n".join(lines)
        assert KEY not in text and "secret of 32 characters" in text
        assert not any(len(token) == 32 and all(c in "0123456789abcdef" for c in token) for token in text.replace(",", " ").replace("(", " ").split())


def test_a_team_that_does_not_exist_stops_the_run_before_anything_is_created():
    with FakeLinear(auto_deliver=True) as server:
        ok, lines = play(server, team="NOPE")
        assert not ok and server.issues == {} and server.webhooks == {} and server.labels == {}


def test_the_script_refuses_to_run_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    assert linear_live_check.main(["--team", "ORC", "--public-url", "https://example.test", "--out", "x.txt"]) == 1
    assert "LINEAR_API_KEY is not set" in capsys.readouterr().err
