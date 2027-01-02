"""The gaps the fifty-ninth review round found: one receipt photographed twice counted twice, and an uploaded receipt that could not be opened again.

Same world as test_automations_db.py (tests/automations_world.py): real Postgres, the app as a process, every vendor a stand-in on loopback.
"""
from __future__ import annotations

import base64
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

psycopg = pytest.importorskip("psycopg", reason="psycopg not installed")
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")
pytest.importorskip("uvicorn")

DSN = os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics")


def _reachable() -> bool:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")

from app.connectors import textract_fake  # noqa: E402
from automations_world import World, free_port  # noqa: E402
from test_automations_db import TOOL_FIELDS  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.start(tmp_path_factory.mktemp("gap59") / "app.log")
    answer = made.call("POST", "/api/tools/textract", json={"fields": TOOL_FIELDS["textract"]})
    assert answer.status_code == 201, answer.text
    yield made
    made.stop()


def photo(world, tag: str, vendor: str, total: str, day: str = "2026-12-20") -> bytes:
    """A picture the reader answers for. The tag makes the bytes its own, as a second shot of the same paper is."""
    image = b"\x89PNG\r\n\x1a\n" + tag.encode()
    world.textract.load(image, [textract_fake.field("VENDOR_NAME", vendor), textract_fake.field("INVOICE_RECEIPT_DATE", day),
                                textract_fake.field("SUBTOTAL", total), textract_fake.field("TOTAL", total)])
    return image


def upload(world, name: str, data: bytes, key: str = "admin") -> dict:
    answer = world.call("POST", "/api/receipts", key=key, json={"name": name, "content_base64": base64.b64encode(data).decode()})
    assert answer.status_code == 200, answer.text
    return answer.json()


def listed(world, receipt_id: str) -> dict:
    return next(r for r in world.call("GET", "/api/receipts").json()["receipts"] if r["id"] == receipt_id)


def test_a_second_photo_of_the_same_receipt_needs_a_look_and_can_still_be_confirmed(world):
    first = upload(world, "shot1.png", photo(world, "a1", "Paper Shop", "108.00"))
    again = upload(world, "shot2.png", photo(world, "a2", "PAPER SHOP", "108.0"))
    assert first["status"] == "ok" and again["status"] == "needs_review"
    assert any("shot1.png" in p for p in again["problems"]), again["problems"]
    assert world.call("POST", "/api/receipts/%s/confirm" % again["id"]).status_code == 200
    assert listed(world, again["id"])["status"] == "confirmed"


def test_the_same_shop_on_the_same_day_with_another_total_is_another_receipt(world):
    assert upload(world, "coffee1.png", photo(world, "b1", "Corner Cafe", "4.50"))["status"] == "ok"
    assert upload(world, "coffee2.png", photo(world, "b2", "Corner Cafe", "6.00"))["status"] == "ok"
    assert upload(world, "coffee3.png", photo(world, "b3", "Corner Cafe", "4.50", day="2026-12-21"))["status"] == "ok"


def test_correcting_who_was_paid_takes_the_warning_off_and_puts_it_back(world):
    upload(world, "ink1.png", photo(world, "c1", "Ink Depot", "30.00"))
    again = upload(world, "ink2.png", photo(world, "c2", "Ink Depot", "30.00"))
    edit = lambda vendor: world.call("POST", "/api/receipts/%s/edit" % again["id"], json={"figures": {}, "vendor": vendor}).json()
    moved = edit("Ink Depot Airport")
    assert (moved["status"], moved["problems"]) == ("ok", [])
    assert edit("ink depot")["status"] == "needs_review"


def test_two_photos_sent_at_once_leave_one_to_be_checked(world):
    shots = [photo(world, "d%d" % i, "Twin Hardware", "75.00") for i in (1, 2)]
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda pair: upload(world, "twin%d.png" % pair[0], pair[1]), enumerate(shots)))
    assert sorted(r["status"] for r in got) == ["needs_review", "ok"], got


def test_an_uploaded_receipt_can_be_opened_again_until_it_is_removed(world):
    image = photo(world, "e1", "Key Cutter", "9.00")
    made = upload(world, "key.png", image)
    assert made["has_file"] is True
    opened = world.call("GET", "/api/receipts/%s/file" % made["id"], key="viewer")
    assert opened.status_code == 200 and opened.content == image and "key.png" in opened.headers["content-disposition"]
    assert world.call("GET", "/api/receipts/%s/file" % made["id"], key="other").status_code == 404
    assert world.call("POST", "/api/receipts/%s/remove" % made["id"]).status_code == 200
    assert world.call("GET", "/api/receipts/%s/file" % made["id"]).status_code == 404
    with psycopg.connect(DSN) as conn:
        assert conn.execute("select count(*) from receipt_file where receipt_id = %s", (made["id"],)).fetchone()[0] == 0


def test_a_receipt_from_before_files_were_kept_takes_its_file_when_it_is_sent_again(world):
    image = photo(world, "f1", "Old Stationer", "12.00")
    made = upload(world, "old.png", image)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("delete from receipt_file where receipt_id = %s", (made["id"],))
    assert listed(world, made["id"])["has_file"] is False
    assert upload(world, "old.png", image)["already_read"] is True
    assert listed(world, made["id"])["has_file"] is True


def test_a_key_with_downloads_off_cannot_open_the_file(world):
    made = upload(world, "locked.png", photo(world, "g1", "Lock Shop", "15.00"))
    key = world.call("POST", "/api/access/keys", json={"label": "no downloads", "role": "viewer", "downloads": False})
    assert key.status_code == 201, key.text
    answer = httpx.get(world.base + "/api/receipts/%s/file" % made["id"], headers={"Authorization": "Bearer " + key.json()["key"]}, timeout=30)
    assert answer.status_code == 403, answer.text
