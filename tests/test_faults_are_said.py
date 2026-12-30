"""A fault on the server reaches the page as a fault on the server. No database is needed: the authenticator stands in for one that is down."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

os.environ.setdefault("DASHBOARD_ORIGIN", "http://localhost:3000")

from app.api.main import app  # noqa: E402
from app.obs import Metrics  # noqa: E402

ORIGIN = os.environ["DASHBOARD_ORIGIN"].split(",")[0]


class _DatabaseDown:
    async def authenticate(self, *args, **kwargs):
        raise ConnectionRefusedError("db down postgresql://u:secret@h/d")

    def __getattr__(self, name):
        return self.authenticate


@pytest.mark.parametrize("path", ["/api/kpis?days=7", "/api/me", "/api/connections", "/api/runs", "/api/esign/requests"])
def test_a_500_still_carries_the_allow_origin_header_and_is_counted(path):
    before = {name: getattr(app.state, name, None) for name in ("authenticator", "metrics")}
    app.state.authenticator, app.state.metrics = _DatabaseDown(), Metrics()

    async def get():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(path, headers={"Origin": ORIGIN, "Authorization": "Bearer not-a-real-key"})

    try:
        response = asyncio.run(get())
        page = app.state.metrics.render(None, True)
    finally:
        app.state.authenticator, app.state.metrics = before["authenticator"], before["metrics"]
    assert response.status_code == 500
    assert response.headers.get("access-control-allow-origin") == ORIGIN
    assert "secret" not in response.text
    assert 'status="500"' in page
