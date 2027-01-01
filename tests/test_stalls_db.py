"""A service that stops answering holds up its own work and nothing else: the running app over HTTP, real Postgres and the vendor stand-ins."""
from __future__ import annotations

import base64
import os
import threading
import time

import httpx
import pytest

from test_automations_db import DSN, PNG, TOOL_FIELDS, _reachable, shopify_delivery, textract_fake
from automations_world import World, free_port

pytestmark = pytest.mark.skipif(not _reachable(), reason="Postgres not reachable, run docker compose up -d")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(DSN, int(os.environ.get("AUTOMATIONS_PORT") or free_port()))
    made.clickup.add_list("901")
    made.start(tmp_path_factory.mktemp("app") / "app.log")
    for tool, fields in TOOL_FIELDS.items():
        answer = made.call("POST", "/api/tools/%s" % tool, json={"fields": fields})
        assert answer.status_code == 201, (tool, answer.text)
    yield made
    made.stop()


def test_parcels_waiting_on_a_hung_tracker_delay_no_other_service(world, monkeypatch):
    release, waiting = threading.Event(), []
    real = world.track17._handle

    def hung(seen):
        waiting.append(1)
        release.wait(60)
        return real(seen)

    monkeypatch.setattr(world.track17, "_handle", hung)
    # more orders at once than the shared pool of worker threads has, which is min(32, processors + 4)
    orders = min(32, (os.cpu_count() or 1) + 4) + 4
    try:
        for n in range(orders):
            body = {"order_id": 7000 + n, "status": "success", "tracking_number": "RR%09dCN" % n, "email": "buyer@example.test",
                    "created_at": "2026-12-20T10:00:00+08:00", "updated_at": "2026-12-20T10:00:00+08:00"}
            assert shopify_delivery(world, "fulfillments/create", body, "w-stall-%d" % n).status_code == 200
        world.until(lambda: waiting)
        time.sleep(3)
        world.textract.load(PNG, [textract_fake.field(k, v) for k, v in (("SUBTOTAL", "80.00"), ("TAX", "1.00"), ("TOTAL", "81.00"))])
        # The limit is shorter than the 30 s the tracker's client waits for an answer, so a read that comes back within it waited on nothing of the tracker's.
        read = httpx.post(world.base + "/api/receipts", headers={"Authorization": "Bearer " + world.keys["operator"]}, timeout=25,
                          json={"name": "taxi.png", "content_base64": base64.b64encode(PNG).decode()})
        assert read.status_code == 200, read.text
    finally:
        release.set()
