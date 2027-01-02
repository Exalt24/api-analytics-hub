"""The running app with every vendor of app/automations/ stood in for, used by test_automations_db.py.

The app is a real uvicorn process (this file run as `python tests/automations_world.py <port>`), reached over HTTP. The vendors are the stand-in servers of
app/connectors/, written from each vendor's documentation, listening on loopback in the calling process, so a test can change what a vendor holds and push its
webhooks. The app is pointed at them with the operator variables; only Shopify, whose address is the store's own domain, needs its client swapped.
"""
from __future__ import annotations

import dataclasses
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import psycopg  # noqa: E402

from app.api.auth import generate_key, hash_key  # noqa: E402
from app.connectors import stored  # noqa: E402
from app.connectors.clickup_fake import FakeClickUp  # noqa: E402
from app.connectors.dropbox_fake import FakeDropbox  # noqa: E402
from app.connectors.klaviyo_fake import FakeKlaviyo  # noqa: E402
from app.connectors.meta_ads_write_fake import FakeMetaWrites  # noqa: E402
from app.connectors.meta_page_fake import FakeMetaPage  # noqa: E402
from app.connectors.servicem8_fake import FakeServiceM8  # noqa: E402
from app.connectors.servicetitan_fake import FakeServiceTitan  # noqa: E402
from app.connectors.shopify_admin_fake import SHOP, TOKEN as SHOPIFY_TOKEN, FakeShopifyAdmin  # noqa: E402
from app.connectors.textract_fake import FakeTextract  # noqa: E402
from app.connectors.track17_fake import Fake17Track  # noqa: E402
from app.crypto import CredentialCipher, generate_key as generate_crypto_key  # noqa: E402

SHOPIFY_WEBHOOK_SECRET = "stand-in-shopify-app-secret"
TICK_SECRET = "stand-in-timer-secret"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class World:
    def __init__(self, dsn: str, port: int):
        self.dsn, self.port = dsn, port
        self.base = "http://127.0.0.1:%d" % port
        self.track17, self.klaviyo, self.clickup, self.dropbox, self.textract = Fake17Track(), FakeKlaviyo(), FakeClickUp(), FakeDropbox(), FakeTextract()
        self.ads, self.page, self.shopify, self.sm8, self.st = FakeMetaWrites(), FakeMetaPage(), FakeShopifyAdmin(), FakeServiceM8(), FakeServiceTitan()
        self.fakes = [self.track17, self.klaviyo, self.clickup, self.dropbox, self.textract, self.ads, self.page, self.shopify, self.sm8, self.st]
        self.process: subprocess.Popen | None = None
        self.credential_keys = "1:%s" % generate_crypto_key()

    # ---- the database: two tenants, one Shopify store on the first
    def reset_database(self) -> None:
        self.tenant, self.other = str(uuid.uuid4()), str(uuid.uuid4())
        self.keys = {name: generate_key() for name in ("admin", "operator", "viewer", "other")}
        self.store = str(uuid.uuid4())
        os.environ["CREDENTIAL_KEYS"] = self.credential_keys
        sealed = stored.seal(CredentialCipher(), self.tenant, self.store, "shopify", {"access_token": SHOPIFY_TOKEN})
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("drop schema if exists public cascade; create schema public")
            for path in sorted((ROOT / "migrations").glob("*.sql")):
                conn.execute(path.read_text(encoding="utf-8"))
            for tenant, slug in ((self.tenant, "first"), (self.other, "second")):
                conn.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
                conn.execute("insert into tenant (id, slug, name) values (%s, %s, %s)", (tenant, slug, slug))
            for name, raw in self.keys.items():
                tenant, role = (self.other, "admin") if name == "other" else (self.tenant, name)
                conn.execute("select set_config('app.tenant_id', %s, false)", (tenant,))
                conn.execute("insert into api_key (tenant_id, key_hash, label, role) values (%s, %s, %s, %s)", (tenant, hash_key(raw), name, role))
            conn.execute("select set_config('app.tenant_id', %s, false)", (self.tenant,))
            conn.execute("insert into platform_connection (id, tenant_id, platform, external_account, credentials_enc) values (%s, %s, 'shopify', %s, %s)",
                         (self.store, self.tenant, SHOP, sealed))

    def rows(self, sql: str, *args):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cur = conn.execute(sql, args)
            return cur.fetchall() if cur.description else []

    # ---- the processes
    def environment(self) -> dict[str, str]:
        return {
            **os.environ, "DATABASE_URL": self.dsn, "CREDENTIAL_KEYS": self.credential_keys, "DASHBOARD_ORIGIN": os.environ.get("DASHBOARD_ORIGIN", "http://localhost:3000"), "PUBLIC_URL": self.base,
            "SHOPIFY_WEBHOOK_SECRET": SHOPIFY_WEBHOOK_SECRET, "TICK_SECRET": TICK_SECRET, "ALLOW_PRIVATE_CONNECTOR_HOSTS": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "TRACK17_BASE_URL": self.track17.base, "KLAVIYO_BASE_URL": self.klaviyo.url, "CLICKUP_BASE_URL": self.clickup.url,
            "DROPBOX_API_URL": self.dropbox.url + "/2", "DROPBOX_CONTENT_URL": self.dropbox.url + "/2", "TEXTRACT_ENDPOINT": self.textract.url,
            "META_ADS_BASE_URL": self.ads.url, "META_PAGE_BASE_URL": self.page.url, "SERVICEM8_BASE_URL": self.sm8.url,
            "SERVICETITAN_API_URL": self.st.url, "SERVICETITAN_AUTH_URL": self.st.url, "STANDIN_SHOPIFY_URL": self.shopify.url,
        }

    def start(self, log: Path) -> None:
        for fake in self.fakes:
            fake.__enter__()
        # the port was picked before the stand-ins took theirs, so one of them can be holding it, and would answer for the app
        taken = {int(fake.url.rsplit(":", 1)[1]) for fake in self.fakes}
        while self.port in taken:
            self.port = free_port()
        self.base = "http://127.0.0.1:%d" % self.port
        self.reset_database()
        self.log = log
        self._launch("wb")

    def restart(self) -> None:
        """The app is killed, as a deploy or a crash stops it, and started again over the same database."""
        self.process.kill()
        self.process.wait(timeout=20)
        self._launch("ab")

    def _launch(self, mode: str) -> None:
        log = self.log
        with log.open(mode) as out:
            self.process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(self.port)], cwd=ROOT, env=self.environment(), stdout=out, stderr=out)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            try:
                httpx.get(self.base + "/health", timeout=1)
                return
            except httpx.HTTPError:
                time.sleep(0.2)
        self.stop()
        raise RuntimeError("the app did not start:\n" + log.read_text(encoding="utf-8", errors="replace")[-3000:])

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=20)
            self.process = None
        for fake in self.fakes:
            fake.__exit__(None, None, None)

    # ---- requests
    def call(self, method: str, path: str, key: str = "admin", **kw) -> httpx.Response:
        headers = {**kw.pop("headers", {}), "Authorization": "Bearer " + self.keys[key]}
        return httpx.request(method, self.base + path, headers=headers, timeout=60, **kw)

    def tick(self) -> None:
        httpx.post(self.base + "/api/webhooks/tick", headers={"Authorization": "Bearer " + TICK_SECRET}, timeout=30).raise_for_status()

    def until(self, read, seconds: float = 20.0):
        """Ask until `read()` answers something true: for work the app does after it has answered."""
        deadline = time.monotonic() + seconds
        while True:
            found = read()
            if found:
                return found
            if time.monotonic() > deadline:
                raise AssertionError("still not there after %d s" % seconds)
            time.sleep(0.2)


def serve(port: int) -> None:
    """The app as `uvicorn app.api.main:app` runs it, with the Shopify connector's https://<shop> requests sent to the stand-in."""
    import uvicorn

    from app.connectors.registry import registry
    from app.connectors.shopify import ShopifyConnector
    from app.connectors.shopify_admin_fake import _Redirect

    def shopify(**values):
        return ShopifyConnector(client=httpx.AsyncClient(transport=_Redirect(os.environ["STANDIN_SHOPIFY_URL"]), timeout=10.0), **values)

    registry._specs["shopify"] = dataclasses.replace(registry.get("shopify"), factory=shopify)
    uvicorn.run("app.api.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    serve(int(sys.argv[1]))
