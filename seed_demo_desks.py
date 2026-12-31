#!/usr/bin/env python
# LIFESPAN: permanent (the demo's Signing, Texting and Publish pages: without it a visitor sees three empty pages)
"""INVENTED records for the signing, texting and publishing pages of the demo tenant.

The signing requests go through the same service as the real path, so each carries its own audit chain. No text or post is left waiting to go out: a sender
that is ever set up on this server must find nothing to send, so every text is already finished and the one waiting post is nearly a year off, on an account
that holds no credentials. Each block is skipped when its page already has records, so running it twice changes nothing.

    python seed_demo.py --desks-only    add these to a database that was already seeded
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from app.esign import service
from app.esign.consent import CURRENT_VERSION

#: Numbers from the block kept for fiction (555-0100 to 555-0199), and addresses that can never be delivered to.
OUR_NUMBER = "+12025550100"
ASHA, BEN, CARLA = "+12025550141", "+12025550172", "+12025550186"
DOCUMENTS = [
    ("Sample service agreement.txt", "Sample Client One", "client.one@example.com", "signed", 6),
    ("Sample renewal letter.txt", "Sample Client Two", "client.two@example.com", "pending", 2),
    ("Sample change order.txt", "Sample Client Three", "client.three@example.com", "declined", 9),
]
BODY = "{name}\n\nA sample document for {signer}. Nothing in it is a real agreement.\n"
SIGNING_TABLES = ("esign_request", "esign_signature", "esign_event")
TEXTS = [
    ("demo-1", ASHA, "Your sample order 1043 shipped today. Reply STOP to stop these texts.", "delivered", "", 3),
    ("demo-2", BEN, "Your sample order 1051 is ready for pickup. Reply STOP to stop these texts.", "delivered", "", 2),
    ("demo-3", CARLA, "Your sample order 1057 shipped today. Reply STOP to stop these texts.", "undelivered", "the carrier could not reach this number", 1),
]
POSTS = [
    ("bluesky", "Sample post: the winter collection is in.", "", "published", "", -5),
    ("pinterest", "", "Sample Pin: gift guide", "failed", "the network refused the image address", -2),
    ("bluesky", "Sample post: the spring preview opens soon.", "", "queued", "", 360),
]


class _SameConnection:
    """Lets the signing service work on the connection the seed already holds, one transaction for each call."""

    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def tenant(self, _tenant_id: str):
        async with self.conn.transaction():
            yield self.conn


async def seed_signing(conn, tenant_id: str, now: datetime) -> int:
    if await conn.fetchval("select count(*) from esign_request"):
        return 0
    return await _sign_documents(conn, tenant_id, now)


async def _sign_documents(conn, tenant_id: str, now: datetime) -> int:
    db = _SameConnection(conn)
    for name, signer, email, state, days in DOCUMENTS:
        made = now - timedelta(days=days)
        body = BODY.format(name=name, signer=signer).encode("utf-8")
        request = await service.create_request(db, tenant_id, actor="demo-admin", document=body, document_name=name, signer_name=signer, signer_email=email,
                                               expires_at=made + timedelta(days=364), now=made)
        if state == "signed":
            await service.sign(db, tenant_id, request["id"], actor="demo-viewer", typed_name=signer, consent=True, consent_version=CURRENT_VERSION,
                               document_sha256=request["document_sha256"], user_agent="sample", client_addr="192.0.2.10", pii_key=b"invented-demo-pii-key-not-a-secret",
                               now=made + timedelta(days=1))
        if state == "declined":
            await service.decline(db, tenant_id, request["id"], actor="demo-viewer", now=made + timedelta(days=1))
    return len(DOCUMENTS)


async def redo_signing(conn, tenant_id: str) -> int:
    """The sample documents an earlier version wrote are made again in today's words. A signing record is append only, so its triggers are off for
    this one transaction, which only the database's owner can do; a request whose document is not one of those is not touched."""
    earlier = "position(convert_to('An invented document', 'UTF8') in document) > 0"
    if not await conn.fetchval("select exists (select 1 from esign_request where %s)" % earlier):
        return 0
    async with conn.transaction():
        for table in SIGNING_TABLES:
            await conn.execute("alter table %s disable trigger user" % table)
        await conn.execute("delete from esign_request where %s" % earlier)  # its signature and audit rows go with it
        for table in SIGNING_TABLES:
            await conn.execute("alter table %s enable trigger user" % table)
        return await _sign_documents(conn, tenant_id, datetime.now(timezone.utc))


async def seed_texting(conn, tenant_id: str, now: datetime) -> int:
    if await conn.fetchval("select count(*) from sms_brand"):
        return 0
    await conn.execute("insert into sms_brand (tenant_id, brand_id, type, status) values ($1::uuid, 'demo-brand', 'low_volume_standard', 'verified')", tenant_id)
    await conn.execute(
        "insert into sms_campaign (tenant_id, campaign_id, brand_id, use_case, marketing, opt_out_reply, help_reply, status) values "
        "($1::uuid, 'order-updates', 'demo-brand', 'Order updates', false, 'You will get no more texts from the sample store.', "
        "'Sample store. Reply STOP to stop.', 'approved')", tenant_id)
    # a number belongs to one tenant in the whole system, so another demo database sharing this one is left alone
    await conn.execute("insert into sms_number (e164, tenant_id, campaign_id) values ($1, $2::uuid, 'order-updates') on conflict (e164) do nothing", OUR_NUMBER, tenant_id)
    for recipient in (ASHA, BEN, CARLA):
        await conn.execute("insert into sms_opt_in (tenant_id, campaign_id, recipient, time_zone, recorded_at) values ($1::uuid, 'order-updates', $2, 'America/New_York', $3)",
                           tenant_id, recipient, now - timedelta(days=20))
    for key, to_number, body, state, detail, days in TEXTS:
        when = now - timedelta(days=days)
        await conn.execute(
            "insert into sms_message (tenant_id, key, from_number, to_number, body, segments, state, detail, attempts, created_at, sent_at) "
            "values ($1::uuid, $2, $3, $4, $5, 1, $6, $7, 1, $8, $8)", tenant_id, key, OUR_NUMBER, to_number, body, state, detail, when)
    await conn.execute("insert into sms_inbound (tenant_id, from_number, to_number, body, received_at) values ($1::uuid, $2, $3, 'STOP', $4)",
                       tenant_id, BEN, OUR_NUMBER, now - timedelta(days=1))
    await conn.execute("insert into sms_opt_out (tenant_id, from_number, recipient, recorded_at, source) values ($1::uuid, $2, $3, $4, 'reply')",
                       tenant_id, OUR_NUMBER, BEN, now - timedelta(days=1))
    return len(TEXTS)


async def seed_publishing(conn, tenant_id: str, now: datetime) -> int:
    if await conn.fetchval("select count(*) from social_account"):
        return 0
    accounts = {}
    for network, account in (("bluesky", "demo-store.invalid"), ("pinterest", "sample-store")):
        accounts[network] = await conn.fetchval("insert into social_account (tenant_id, network, account) values ($1::uuid, $2, $3) returning id", tenant_id, network, account)
    for network, text, title, state, detail, days in POSTS:
        await conn.execute("insert into social_post (tenant_id, account_id, text, title, state, detail, publish_at) values ($1::uuid, $2, $3, $4, $5, $6, $7)",
                           tenant_id, accounts[network], text, title, state, detail, now + timedelta(days=days))
    return len(POSTS)


async def seed_desks(conn, tenant_id: str) -> dict[str, int]:
    """Add the invented records. `conn` already carries the tenant setting."""
    now = datetime.now(timezone.utc)
    return {"signing": await seed_signing(conn, tenant_id, now), "texts": await seed_texting(conn, tenant_id, now), "posts": await seed_publishing(conn, tenant_id, now)}
