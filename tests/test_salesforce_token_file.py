"""A connected app that rotates refresh tokens ends the old one at its first use, so a script on a clock has to write the new one down."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.connectors.salesforce_fake import FakeSalesforce  # noqa: E402

spec = importlib.util.spec_from_file_location("sync_salesforce", ROOT / "scripts" / "sync_salesforce.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


async def signs_in(args, *, platform, connector, default_end):
    await connector.verify()
    await connector.aclose()
    return 0


def test_the_new_refresh_token_is_written_into_the_token_file_so_the_next_run_signs_in(monkeypatch, tmp_path, capsys):
    held = tmp_path / "salesforce.json"
    held.write_text(json.dumps({"client_id": "app", "client_secret": "app-SECRET", "refresh_token": "first-SECRET"}), encoding="utf-8")
    monkeypatch.setattr(script, "run_connection_sync", signs_in)
    for name in ("SALESFORCE_CLIENT_ID", "SALESFORCE_CLIENT_SECRET", "SALESFORCE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with FakeSalesforce(client_id="app", client_secret="app-SECRET", refresh_token="first-SECRET", rotate=True) as fake:
        monkeypatch.setenv("SALESFORCE_INSTANCE_URL", fake.url)
        monkeypatch.setenv("SALESFORCE_LOGIN_URL", fake.url)
        monkeypatch.setenv("SALESFORCE_CURRENCY", "USD")
        monkeypatch.setenv("SALESFORCE_TOKEN_FILE", str(held))
        assert asyncio.run(script.run(argparse.Namespace())) == 0
        second = json.loads(held.read_text(encoding="utf-8"))["refresh_token"]
        assert second != "first-SECRET"
        assert asyncio.run(script.run(argparse.Namespace())) == 0
        assert json.loads(held.read_text(encoding="utf-8"))["refresh_token"] != second
    assert "SECRET" not in capsys.readouterr().err


def test_a_token_file_that_cannot_be_read_stops_the_run_with_its_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SALESFORCE_TOKEN_FILE", str(tmp_path / "missing.json"))
    assert asyncio.run(script.run(argparse.Namespace())) == 2
    assert "could not be read" in capsys.readouterr().err
