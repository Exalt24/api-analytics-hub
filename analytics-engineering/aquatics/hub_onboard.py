"""The hub side of onboarding a company: a tenant, an encrypted connection, a sync schedule and one sync, all from the company file.

The company file's `hub` block names the tenant slug and its connections (`platform` and `external_account`; QuickBooks is the one platform this scenario ships, run against a
stand-in QuickBooks server that serves the company's own generated invoices, never a live company). Ids are derived from the slug (uuid5), so running it again finds the same
tenant and the same connection. The sync runs through the hub's own SyncRunner as the `sync_worker` role and writes dated snapshots under row level security; nothing here
filters by tenant, the database does.

Needs the repo's virtualenv (asyncpg, cryptography, httpx), not only the dbt one. The hub's migrations must already be applied (README, "Run it").
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("AQ_REPO_ROOT", HERE.parents[1]))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))
import pgdb  # noqa: E402

SUPPORTED_PLATFORMS = ("quickbooks",)
CADENCE_SECONDS = 86400


class HubConfigError(ValueError):
    pass


def hub_block(cfg: dict) -> dict:
    block = cfg.get("hub")
    if not block or not block.get("tenant_slug") or not block.get("connections"):
        raise HubConfigError("the company file needs a hub block with a tenant_slug and a list of connections")
    for c in block["connections"]:
        if c.get("platform") not in SUPPORTED_PLATFORMS or not str(c.get("external_account", "")).isdigit():
            raise HubConfigError(f"a hub connection needs platform in {list(SUPPORTED_PLATFORMS)} and a numeric external_account, got {c!r}")
    return block


def tenant_id_for(slug: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, "analytics-hub:tenant:" + slug)


def connection_id_for(tenant_id: uuid.UUID, platform: str, account: str) -> uuid.UUID:
    return uuid.uuid5(tenant_id, f"{platform}:{account}")


def invoice_rows(rows: dict[str, list[list]]) -> list[dict]:
    """The company's invoices as the stand-in server serves them."""
    return [{"id": r[1], "date": r[5].isoformat(), "total": Decimal(r[6]) / 100, "voided": r[7] == "void", "balance": Decimal(0) if r[7] == "paid" else Decimal(r[6]) / 100}
            for r in rows["invoices"]]


def register(dsn: str, cfg: dict, token: str) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Create (or find) the tenant, its encrypted connections and their schedules. Returns the tenant id and connection ids by account."""
    from app.crypto import CredentialCipher, generate_key

    os.environ.setdefault("CREDENTIAL_KEYS", "1:" + generate_key())
    cipher = CredentialCipher()
    block = hub_block(cfg)
    tid = tenant_id_for(block["tenant_slug"])
    conns: dict[str, uuid.UUID] = {}
    conn = pgdb.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("grant usage on schema public to sync_worker")
            cur.execute("select set_config('app.tenant_id', %s, false)", (str(tid),))
            cur.execute("insert into tenant (id, slug, name) values (%s, %s, %s) on conflict (id) do nothing", (str(tid), block["tenant_slug"], cfg["name"]))
            for c in block["connections"]:
                cid = connection_id_for(tid, c["platform"], c["external_account"])
                blob = cipher.encrypt(json.dumps({"access_token": token}), CredentialCipher.aad(str(tid), str(cid), c["platform"]))
                cur.execute(
                    "insert into platform_connection (id, tenant_id, platform, external_account, display_name, credentials_enc, scopes) values (%s, %s, %s, %s, %s, %s, %s) "
                    "on conflict (id) do update set credentials_enc = excluded.credentials_enc", (str(cid), str(tid), c["platform"], c["external_account"], cfg["name"] + " " + c["platform"], blob, ["read_invoices"]))
                cur.execute("insert into sync_schedule (connection_id, tenant_id, cadence_seconds, jitter_seconds) values (%s, %s, %s, %s) on conflict (connection_id) do nothing",
                            (str(cid), str(tid), CADENCE_SECONDS, int(cid.int % CADENCE_SECONDS)))
                conns[c["external_account"]] = cid
    finally:
        conn.close()
    return tid, conns


async def _sync(dsn: str, cfg: dict, rows: dict[str, list[list]], tid: uuid.UUID, conns: dict[str, uuid.UUID], token: str) -> dict:
    import httpx

    from app.connectors.quickbooks import QuickBooksConnector
    from app.connectors.quickbooks_fake import FakeQuickBooks
    from app.db import Database
    from app.sync.runner import SyncRunner

    start, end = date.fromisoformat(cfg["history_start"]), date.fromisoformat(cfg["as_of"]) + timedelta(days=1)
    out: dict = {}
    with FakeQuickBooks(token=token) as server:
        for account, cid in conns.items():
            server.set_company(account, name=cfg["name"])
            for inv in invoice_rows(rows):
                server.add_invoice(account, inv["id"], inv["date"], inv["total"], balance=inv["balance"], currency="USD", voided=inv["voided"])
            connector = QuickBooksConnector(realm_id=account, access_token=token, currency="USD", base_url=server.url, client=httpx.AsyncClient(trust_env=False, timeout=30))
            db = Database(dsn, max_size=2, role="sync_worker")
            await db.connect()
            try:
                outcome = await SyncRunner(db).run_once(tenant_id=str(tid), connection_id=str(cid), connector=connector, window_start=start, window_end=end, trigger="backfill")
            finally:
                await connector.aclose()
                await db.close()
            out[account] = {"status": outcome.status, "rows_written": outcome.rows_written, "api_calls": outcome.api_calls, "error": outcome.error_code}
    return out


def onboard_hub(dsn: str, cfg: dict, rows: dict[str, list[list]]) -> dict:
    token = secrets.token_hex(16)  # a stand-in token for the stand-in server, used for the run and stored encrypted; it is not a credential for anything
    tid, conns = register(dsn, cfg, token)
    syncs = asyncio.run(_sync(dsn, cfg, rows, tid, conns, token))
    bad = {a: s for a, s in syncs.items() if s["status"] != "succeeded"}
    if bad:
        raise RuntimeError(f"the sync did not succeed: {bad}")
    return {"tenant_id": str(tid), "slug": cfg["hub"]["tenant_slug"], "connections": {a: str(c) for a, c in conns.items()}, "syncs": syncs, "fingerprint": hub_fingerprint(dsn, tid)}


def hub_fingerprint(dsn: str, tenant_id: uuid.UUID | str) -> list:
    """Row count and an md5 over the stored snapshots of one tenant (metric, day, value and currency; not the ids or the sync time, which differ by design)."""
    conn = pgdb.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "select count(*), coalesce(md5(string_agg(metric_key || '|' || observed_on::text || '|' || value_numeric::text || '|' || coalesce(currency, ''), ',' "
                "order by metric_key, observed_on)), '') from metric_snapshot where tenant_id = %s", (str(tenant_id),))
            n, checksum = cur.fetchone()
    finally:
        conn.close()
    return [int(n), checksum]


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Print the row count and checksum of one hub tenant's stored snapshots.")
    ap.add_argument("--fingerprint", metavar="TENANT_SLUG", required=True)
    ap.add_argument("--dsn", default=os.environ.get("ANALYTICS_TEST_DSN", "postgresql://analytics:analytics@127.0.0.1:5433/analytics"))
    args = ap.parse_args()
    n, checksum = hub_fingerprint(args.dsn, tenant_id_for(args.fingerprint))
    print("%s snapshots rows %6d  checksum %s" % (args.fingerprint, n, checksum or "-"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
