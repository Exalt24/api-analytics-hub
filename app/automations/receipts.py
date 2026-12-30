"""Receipts read by Amazon Textract, checked to the cent, kept, and filed into Dropbox when it is connected.

A receipt arrives as an upload (POST /api/receipts) or as a file dropped in the watched Dropbox folder, which Dropbox's webhook and the clock both read. The same
file is one row however it arrives (its SHA-256). A receipt whose figures do not add up is marked for a person, who confirms it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from app.automations import tools
from app.orchestration.dropbox import ConflictError, FolderWatcher
from app.orchestration.errors import ApiError, AuthError, RateLimitedError
from app.orchestration.textract import TextractClient, reconcile

log = logging.getLogger("hub")

MAX_BYTES = 5 * 1024 * 1024
READABLE = (".png", ".jpg", ".jpeg", ".pdf", ".tif", ".tiff")
_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def _safe_name(name: str) -> str:
    return (_UNSAFE.sub("_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .") or "receipt")[-80:]


def _row(row) -> dict[str, Any]:
    return {"id": str(row["id"]), "name": row["name"], "source": row["source"], "fields": json.loads(row["fields"]), "problems": json.loads(row["problems"]),
            "status": row["status"], "filed_path": row["filed_path"], "filed_link": row["filed_link"], "filing_problem": row["filing_problem"],
            "created_at": row["created_at"].isoformat()}


async def _file(app_db, worker_db, tenant_id: str, receipt_id: str, sha: str, name: str, data: bytes) -> None:
    """Put the file in the filing folder. A failure is written on the receipt; the same file given again tries once more."""
    dropbox = await tools.load(worker_db, tenant_id, "dropbox")
    if dropbox is None:
        return
    path = "%s/%s/%s-%s" % (dropbox.values["filed_folder"].rstrip("/"), datetime.now(timezone.utc).strftime("%Y-%m"), sha[:10], _safe_name(name))
    client = dropbox.client()
    filed, link, problem = None, None, None
    try:
        filed = (await asyncio.to_thread(client.upload, path, data, autorename=True)).path or path
        if dropbox.values.get("share_links", "").lower() == "yes":
            link = await asyncio.to_thread(client.create_shared_link, filed)
    except Exception as exc:  # noqa: BLE001  the figures are kept whatever Dropbox does
        log.warning("receipt not filed", extra={"event": "receipt_not_filed"})
        problem = ("%s: %s" % (type(exc).__name__, exc))[:300]
    finally:
        client.close()
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update receipt set filed_path = $2, filed_link = $3, filing_problem = $4 where id = $1::uuid", receipt_id, filed, link, problem)


async def read(app_db, worker_db, tenant_id: str, name: str, data: bytes, source: str) -> dict[str, Any]:
    """One file in, one receipt row out. Raises NotConnected without Textract, and lets a refusal that waiting or a person fixes rise: nothing is kept for it."""
    sha = hashlib.sha256(data).hexdigest()
    async with app_db.tenant(tenant_id) as conn:
        known = await conn.fetchrow("select * from receipt where sha256 = $1", sha)
    if known is not None:
        if known["filed_path"] is None:
            await _file(app_db, worker_db, tenant_id, str(known["id"]), sha, known["name"], data)
        return {**await _get(app_db, tenant_id, str(known["id"])), "already_read": True}
    reader = (await tools.need(worker_db, tenant_id, "textract")).client()
    try:
        document = await asyncio.to_thread(reader.analyze_expense, data)
        fields = TextractClient.summary(document)
        problems = reconcile(fields)
    except ApiError as exc:
        if isinstance(exc, (AuthError, RateLimitedError)) or exc.retryable or exc.status >= 500:
            raise
        fields, problems = {}, ["the reader could not read this file"]
    finally:
        reader.close()
    kept = {kind: {"amount": str(amount), "confidence": round(confidence, 1)} for kind, (amount, confidence) in fields.items()}
    async with app_db.tenant(tenant_id) as conn:
        receipt_id = await conn.fetchval(
            "insert into receipt (tenant_id, sha256, name, source, fields, problems, status) values ($1::uuid, $2, $3, $4, $5::jsonb, $6::jsonb, $7) "
            "on conflict (tenant_id, sha256) do update set name = receipt.name returning id",
            tenant_id, sha, name[:200], source, json.dumps(kept), json.dumps(problems), "needs_review" if problems else "ok")
    await _file(app_db, worker_db, tenant_id, str(receipt_id), sha, name, data)
    return await _get(app_db, tenant_id, str(receipt_id))


async def _get(app_db, tenant_id: str, receipt_id: str) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        return _row(await conn.fetchrow("select * from receipt where id = $1::uuid", receipt_id))


async def listed(app_db, tenant_id: str) -> list[dict[str, Any]]:
    async with app_db.tenant(tenant_id) as conn:
        return [_row(r) for r in await conn.fetch("select * from receipt order by created_at desc limit 100")]


async def confirm(app_db, tenant_id: str, receipt_id: str) -> bool:
    async with app_db.tenant(tenant_id) as conn:
        return bool(await conn.fetchval("update receipt set status = 'confirmed', confirmed_at = now() where id = $1::uuid returning 1", receipt_id))


async def process_inbox(app_db, worker_db, tenant_id: str) -> dict[str, int]:
    """Read what is new in the watched folder. The folder cursor moves only when every new file was dealt with, so a failed read is offered again."""
    dropbox = await tools.load(worker_db, tenant_id, "dropbox")
    if dropbox is None or await tools.load(worker_db, tenant_id, "textract") is None:
        return {"read": 0, "skipped": 0}
    client = dropbox.client()
    count = {"read": 0, "skipped": 0}
    try:
        watcher = FolderWatcher(client, dropbox.values["inbox_folder"].rstrip("/"), dropbox.settings.get("cursor"))
        try:
            listing = await asyncio.to_thread(watcher.poll)
        except ConflictError as exc:
            if exc.tag != "path":
                raise
            await tools.set_problem(app_db, tenant_id, "dropbox", "The folder to read is not there yet.")
            return count
        for entry in listing.entries:
            path = str(entry.get("path_lower") or "")
            if entry.get(".tag") != "file" or not path.endswith(READABLE) or int(entry.get("size") or 0) > MAX_BYTES:
                count["skipped"] += entry.get(".tag") == "file"
                continue
            data = await asyncio.to_thread(client.download, path, max_bytes=MAX_BYTES)
            result = await read(app_db, worker_db, tenant_id, str(entry.get("name") or path), data, "dropbox")
            count["read"] += not result.get("already_read", False)
        watcher.commit(listing)
        await tools.set_setting(app_db, tenant_id, "dropbox", "cursor", watcher.cursor)
        await tools.set_problem(app_db, tenant_id, "dropbox", None)
    except Exception as exc:
        await tools.set_problem(app_db, tenant_id, "dropbox", "The folder could not be read: %s" % exc)
        raise
    finally:
        client.close()
    return count
