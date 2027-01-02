"""Receipts read by Amazon Textract, checked to the cent, kept with their files, and filed into Dropbox when it is connected.

A receipt arrives as an upload (POST /api/receipts) or as a file dropped in the watched Dropbox folder, which Dropbox's webhook and the clock both read. The same
file is one row however it arrives (its SHA-256), also when it arrives twice at once. A receipt whose figures do not add up, or whose payee, date and total are
those of one already listed (a second photo of it), is marked for a person, who confirms it, corrects it or removes it. A file the folder holds that cannot be taken is listed with why. One Dropbox did not take, or made no link for, is kept until it
has: the clock tries it again.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app import holds, outside
from app.automations import tools
from app.automations.words import AGAIN, Named, again, why
from app.orchestration.dropbox import ConflictError, FolderWatcher, content_hash
from app.orchestration.errors import ApiError, AuthError, RateLimitedError
from app.orchestration.textract import TextractClient, UnreadableDocument, header, reconcile

log = logging.getLogger("hub")

MAX_BYTES = 5 * 1024 * 1024
READABLE = (".png", ".jpg", ".jpeg", ".pdf", ".tif", ".tiff")
_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]+")
_GROUPED = re.compile(r"-?\d{1,3}(,\d{3})+(\.\d*)?")
_AMOUNT = re.compile(r"-?\d{1,12}(\.\d{1,3})?")
#: The figures a person can correct, by the name the form gives each.
FIGURES = {"SUBTOTAL": "Subtotal", "DISCOUNT": "Discount", "TAX": "Tax", "TOTAL": "Total"}
#: How often a request looks again at a file another request is reading (app/holds.py).
LOOK_AGAIN = 0.2
#: Minutes before a filing that failed is tried again, by how often it has failed; the last holds from then on.
FILE_AGAIN = [1, 5, 15, 60, 180, 360]
#: What a receipt says while Dropbox has been asked and has not answered, and goes on saying when the server stops in between.
UNCONFIRMED = "Dropbox has not confirmed it yet." + AGAIN
UNLINKED = "The file is filed, but its shared link is not made yet." + AGAIN
#: Its filed copy is not where it was put, so there is nothing to make a link for.
MOVED = "The file is filed, but it was moved or deleted in Dropbox before its link was made, so it has none."


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


class Busy(RuntimeError):
    """Another request is still reading this file."""


#: how the note about a second photo begins, which is how a later correction finds it to take it away
TWICE = "It looks like a receipt already listed"
_SELECT = "select receipt.*, exists(select 1 from receipt_file f where f.receipt_id = receipt.id) as has_file from receipt "


#: said for a receipt that is not there: on a screen, that is one someone removed
REMOVED = "That receipt was already removed."


class Stale(RuntimeError):
    """The figures were changed after the screen that asks to confirm them was drawn."""


def _safe_name(name: str) -> str:
    return (_UNSAFE.sub("_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .") or "receipt")[-80:]


def _row(row) -> dict[str, Any]:
    fields, details = json.loads(row["fields"]), json.loads(row["details"])
    return {"id": str(row["id"]), "name": row["name"], "source": row["source"], "fields": fields, "problems": json.loads(row["problems"]),
            "status": row["status"], "filed_path": row["filed_path"], "filed_link": row["filed_link"], "filing_problem": row["filing_problem"],
            "vendor": details.get("vendor"), "receipt_date": details.get("receipt_date"), "currency": details.get("currency"), "readable": bool(fields),
            "has_file": row["has_file"], "created_at": row["created_at"].isoformat()}


async def _twice(conn, tenant_id: str, receipt_id: str, details: dict, fields: dict) -> str | None:
    """The note for a receipt whose payee, date and total are those of another one listed, or None."""
    vendor, day, total = details.get("vendor"), details.get("receipt_date"), (fields.get("TOTAL") or {}).get("amount")
    if not (vendor and day and total):
        return None
    # held until the row is written, so that two photos read at once do not each miss the other
    await conn.execute("select pg_advisory_xact_lock(hashtextextended('receipt-twice:' || $1, 0))", tenant_id)
    other = await conn.fetchval("select name from receipt where id <> $1::uuid and removed_at is null and lower(details ->> 'vendor') = lower($2) and details ->> 'receipt_date' = $3 "
                                "and (fields -> 'TOTAL' ->> 'amount')::numeric = $4 order by created_at limit 1", receipt_id, vendor, day, Decimal(total))
    return None if other is None else "%s (%s): the same payee, date and total. Confirm it if it is another one, or remove it." % (TWICE, other)


async def _keep_file(conn, tenant_id: str, receipt_id: str, data: bytes) -> None:
    await conn.execute("insert into receipt_file (receipt_id, tenant_id, content) select id, $2::uuid, $3 from receipt where id = $1::uuid and removed_at is null "
                       "on conflict (receipt_id) do nothing", receipt_id, tenant_id, data)


def _owed(dropbox, filed: str | None, link: str | None) -> bool:
    return filed is None or (link is None and dropbox.values.get("share_links", "").lower() == "yes")


async def _say_waiting(conn, receipt_id: str) -> None:
    await conn.execute("update receipt set filing_problem = coalesce(filing_problem, case when filed_path is null then $2 else $3 end) where id = $1::uuid "
                       "and exists (select 1 from receipt_unfiled where receipt_id = $1::uuid)", receipt_id, UNCONFIRMED, UNLINKED)


async def _file(app_db, worker_db, tenant_id: str, receipt_id: str, sha: str, name: str, data: bytes) -> None:
    """Put the file in the filing folder and make its link. What fails is said on the receipt, and the bytes are kept in `receipt_unfiled` for the clock to try again."""
    dropbox = await tools.load(worker_db, tenant_id, "dropbox")
    if dropbox is None:
        return
    async with app_db.tenant(tenant_id) as conn:
        held = await conn.fetchrow("select r.filed_path, r.filed_link, u.path, u.tries from receipt r left join receipt_unfiled u on u.receipt_id = r.id where r.id = $1::uuid", receipt_id)
    folder = dropbox.values["filed_folder"].rstrip("/")
    filed, link, path, tries = held["filed_path"], held["filed_link"], held["path"], held["tries"]
    if path is None or not path.lower().startswith(folder.lower() + "/"):
        path, tries = "%s/%s/%s-%s" % (folder, datetime.now(timezone.utc).strftime("%Y-%m"), sha[:10], _safe_name(name)), None
    if _owed(dropbox, filed, link):
        # written down before Dropbox is asked: a server stopped while filing leaves a row the clock files, and the receipt says it is waiting
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute(
                "insert into receipt_unfiled (receipt_id, tenant_id, content, path, tries) select id, $2::uuid, $3, $4, 1 from receipt where id = $1::uuid and removed_at is null "
                "on conflict (receipt_id) do update set path = excluded.path, tries = receipt_unfiled.tries + 1, next_try_at = now()", receipt_id, tenant_id, data, path)
            await _say_waiting(conn, receipt_id)
    client = dropbox.client()
    problem, lost = None, False
    try:
        if filed is None and tries:
            # an earlier try may have landed although no answer came back: it is looked for before anything is sent again
            found = await outside.run("dropbox", client.find_file, path)
            if found is not None and found.get("content_hash") == content_hash(data):
                filed = str(found.get("path_display") or path)
        if filed is None:
            filed = (await outside.run("dropbox", client.upload, path, data, autorename=True)).path or path
        if link is None and dropbox.values.get("share_links", "").lower() == "yes":
            link = await outside.run("dropbox", client.create_shared_link, filed)
    except Exception as exc:  # noqa: BLE001  the figures are kept whatever Dropbox does
        log.warning("receipt not filed", extra={"event": "receipt_not_filed"})
        lost = filed is not None and isinstance(exc, ConflictError) and exc.tag == "path" and "not_found" in str(exc.error)
        if lost:
            problem = MOVED
        else:
            said = why("Dropbox", exc, replace=tools.dropbox_replace(dropbox.values))
            if filed is not None:
                said = "The file is filed, but no shared link was made. " + said
            problem = said[:300 - len(AGAIN)] + AGAIN
    finally:
        client.close()
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update receipt set filed_path = $2, filed_link = $3, filing_problem = $4 where id = $1::uuid", receipt_id, filed, link, problem)
        if problem is None or lost:
            await conn.execute("delete from receipt_unfiled where receipt_id = $1::uuid", receipt_id)
        else:
            await conn.execute("update receipt_unfiled set next_try_at = now() + make_interval(mins => ($2::int[])[least(greatest(tries, 1), cardinality($2::int[]))]) "
                               "where receipt_id = $1::uuid", receipt_id, FILE_AGAIN)


async def file_due(app_db, worker_db, limit: int = 10) -> int:
    """The clock's turn: receipts Dropbox has not taken yet. One whose tool is disconnected waits until it is connected again."""
    async with worker_db.unscoped() as conn:
        rows = await conn.fetch("select u.tenant_id, u.receipt_id from receipt_unfiled u join tool_connection t on t.tenant_id = u.tenant_id and t.tool = 'dropbox' "
                                "where u.next_try_at <= now() order by u.next_try_at limit $1", limit)
    for row in rows:
        tenant_id, receipt_id = str(row["tenant_id"]), str(row["receipt_id"])
        # held as a reading holds it, so an upload of the same file at this moment does not file it a second time
        async with app_db.tenant(tenant_id) as conn:
            held = await conn.fetchrow("update receipt r set reading_until = now() + $2::text::interval from receipt_unfiled u where r.id = $1::uuid and u.receipt_id = r.id "
                                       "and u.next_try_at <= now() and r.removed_at is null and (r.reading_until is null or r.reading_until < now()) returning r.sha256, r.name, u.content",
                                       receipt_id, holds.INTERVAL)
        if held is None:
            continue
        beat = holds.keep(_renewal(app_db, tenant_id, receipt_id))
        try:
            await _file(app_db, worker_db, tenant_id, receipt_id, held["sha256"], held["name"], bytes(held["content"]))
        except Exception:  # noqa: BLE001  one receipt never keeps the others from being filed
            log.exception("a filing could not be tried", extra={"event": "filing_failed"})
        finally:
            await holds.drop(beat)
            async with app_db.tenant(tenant_id) as conn:
                await conn.execute("update receipt set reading_until = null where id = $1::uuid", receipt_id)
    return len(rows)


def _renewal(app_db, tenant_id: str, receipt_id: str):
    async def renew() -> None:
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update receipt set reading_until = now() + $2::text::interval where id = $1::uuid", receipt_id, holds.INTERVAL)

    return renew


async def _claim(app_db, tenant_id: str, sha: str, name: str, source: str):
    """The row of this file, held for this request. A file not seen before gets a row that stays hidden until it is read. Waits while another request holds it."""
    for _ in range(int(90 / LOOK_AGAIN)):
        async with app_db.tenant(tenant_id) as conn:
            row = await conn.fetchrow(
                "insert into receipt (tenant_id, sha256, name, source, status, removed_at, reading_until) values ($1::uuid, $2, $3, $4, 'needs_review', now(), "
                "now() + $5::text::interval) on conflict (tenant_id, sha256) do nothing returning *", tenant_id, sha, name[:200], source, holds.INTERVAL)
            row = row or await conn.fetchrow(
                "update receipt set reading_until = now() + $2::text::interval where sha256 = $1 and (reading_until is null or reading_until < now()) returning *", sha, holds.INTERVAL)
        if row is not None:
            return row
        await asyncio.sleep(LOOK_AGAIN)
    raise Busy("That file is still being read. Look at the list in a minute.")


async def read(app_db, worker_db, tenant_id: str, name: str, data: bytes, source: str) -> dict[str, Any]:
    """One file in, one receipt row out. Raises NotConnected without Textract, and lets a refusal that waiting or a person fixes rise: nothing is kept for it."""
    sha = hashlib.sha256(data).hexdigest()
    held = await _claim(app_db, tenant_id, sha, name, source)
    receipt_id = str(held["id"])
    beat = holds.keep(_renewal(app_db, tenant_id, receipt_id))
    try:
        if held["removed_at"] is None:
            # one read before files were kept takes this copy of it
            async with app_db.tenant(tenant_id) as conn:
                await _keep_file(conn, tenant_id, receipt_id, data)
            if held["filed_path"] is None:
                await _file(app_db, worker_db, tenant_id, receipt_id, sha, held["name"], data)
            return {**await _get(app_db, tenant_id, receipt_id), "already_read": True}
        # new, or removed by a person and given again: read from the start
        reader = Named("Amazon Textract", (await tools.need(worker_db, tenant_id, "textract")).client())
        details: dict[str, str] = {}
        try:
            document = await outside.run("textract", reader.analyze_expense, data)
            fields = TextractClient.summary(document)
            details = header(document)
            problems = reconcile(fields)
        except UnreadableDocument:
            # only a refusal of the file is kept on it: a fault of the account or the service is said to the person, and the file is offered again
            fields, problems = {}, ["the reader could not read this file"]
        finally:
            reader.close()
        kept = {kind: {"amount": str(amount), "confidence": round(confidence, 1)} for kind, (amount, confidence) in fields.items()}
        dropbox = await tools.load(worker_db, tenant_id, "dropbox")
        async with app_db.tenant(tenant_id) as conn:
            twice = await _twice(conn, tenant_id, receipt_id, details, kept)
            if twice:
                problems = [*problems, twice]
            await conn.execute(
                "update receipt set name = $2, source = $3, fields = $4::jsonb, problems = $5::jsonb, status = $6, details = $7::jsonb, removed_at = null, confirmed_at = null, filing_problem = null, "
                "created_at = now() where id = $1::uuid",
                receipt_id, name[:200], source, json.dumps(kept), json.dumps(problems), "needs_review" if problems else "ok", json.dumps(details))
            await _keep_file(conn, tenant_id, receipt_id, data)
            if dropbox is not None and _owed(dropbox, held["filed_path"], held["filed_link"]):
                # in the same step as the row is shown: it is never listed as done with nothing holding the file for Dropbox
                await conn.execute("insert into receipt_unfiled (receipt_id, tenant_id, content, path, tries) values ($1::uuid, $2::uuid, $3, '', 0) "
                                   "on conflict (receipt_id) do nothing", receipt_id, tenant_id, data)
                await _say_waiting(conn, receipt_id)
        # also when the file is already there: a link it was still owed went with the removal
        await _file(app_db, worker_db, tenant_id, receipt_id, sha, name, data)
        return await _get(app_db, tenant_id, receipt_id)
    finally:
        await holds.drop(beat)
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update receipt set reading_until = null where id = $1::uuid", receipt_id)


async def _get(app_db, tenant_id: str, receipt_id: str) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        return _row(await conn.fetchrow(_SELECT + "where id = $1::uuid", receipt_id))


_NEWEST = "(select id from receipt where removed_at is null order by created_at desc limit 100)"


async def older(app_db, tenant_id: str) -> bool:
    """Whether `listed` leaves any receipt out."""
    async with app_db.tenant(tenant_id) as conn:
        return bool(await conn.fetchval("select exists(select 1 from receipt where removed_at is null and status <> 'needs_review' and id not in " + _NEWEST + ")"))


async def listed(app_db, tenant_id: str, find: str = "") -> list[dict[str, Any]]:
    """The newest receipts and every one still to be checked, or those whose file name or payee holds `find`."""
    async with app_db.tenant(tenant_id) as conn:
        if find:
            return [_row(r) for r in await conn.fetch(
                _SELECT + "where removed_at is null and (position(lower($1) in lower(name)) > 0 or position(lower($1) in lower(coalesce(details ->> 'vendor', ''))) > 0) "
                "order by created_at desc limit 100", find)]
        # one still to be checked stays listed however old it is: this list is the only way to it
        return [_row(r) for r in await conn.fetch(
            _SELECT + "where removed_at is null and (status = 'needs_review' or id in " + _NEWEST + ") order by created_at desc")]


async def everything(app_db, tenant_id: str) -> list[dict[str, Any]]:
    """Every receipt held, for the books: the list on the screen shows only the newest."""
    async with app_db.tenant(tenant_id) as conn:
        return [_row(r) for r in await conn.fetch(_SELECT + "where removed_at is null order by details ->> 'receipt_date' nulls last, created_at")]      # no cap: a cut list loses the newest


async def confirm(app_db, tenant_id: str, receipt_id: str, seen: dict[str, str] | None = None) -> bool:
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select fields from receipt where id = $1::uuid and removed_at is null for update", receipt_id)
        if row is None:
            return False
        if not json.loads(row["fields"]):
            raise Refused("No figures were read from this file, so there is nothing to confirm. Correct it or remove it.")
        if seen is not None and seen != {kind: figure["amount"] for kind, figure in json.loads(row["fields"]).items()}:
            raise Stale("These figures were changed since you saw them. Check them again.")
        await conn.execute("update receipt set status = 'confirmed', confirmed_at = now() where id = $1::uuid", receipt_id)
    return True


def _corrected(figures: dict[str, str], vendor: str | None, receipt_date: str | None, currency: str | None) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """What a person typed, checked: the figures and the details to set, None for one to take away. Raises Refused with the field's own name."""
    amounts: dict[str, str | None] = {}
    for kind, typed in figures.items():
        if kind not in FIGURES:
            raise Refused("Unknown figure: %s." % kind[:40])
        text = typed.strip()
        # a comma is taken only as a thousands mark: "42,50" read without it would be a hundred times too large
        if _GROUPED.fullmatch(text):
            text = text.replace(",", "")
        if "," in text:
            raise Refused("%s: write the decimals after a full stop, like 42.50." % FIGURES[kind])
        if text and not _AMOUNT.fullmatch(text):
            raise Refused("%s: write an amount like 86.00." % FIGURES[kind])
        amounts[kind] = text or None
    details: dict[str, str | None] = {}
    if vendor is not None:
        details["vendor"] = " ".join(vendor.split())[:120] or None
    if receipt_date is not None:
        text = receipt_date.strip()
        if text:
            try:
                day = date.fromisoformat(text) if len(text) == 10 else None
            except ValueError:
                day = None
            if day is None:
                raise Refused("Date: write a date, like 2026-12-24.")
            if day > datetime.now(timezone.utc).date() + timedelta(days=1):
                raise Refused("Date: that day has not come yet.")
        details["receipt_date"] = text or None
    if currency is not None:
        text = currency.strip().upper()
        if text and not re.fullmatch(r"[A-Z]{3}", text):
            raise Refused("Currency: write the three letter code, like USD.")
        details["currency"] = text or None
    return amounts, details


async def edit(app_db, tenant_id: str, receipt_id: str, figures: dict[str, str], vendor: str | None, receipt_date: str | None, currency: str | None,
               seen: dict[str, str] | None = None) -> dict[str, Any]:
    """Keep a person's correction and check the sums again. A figure a person typed counts as certain."""
    amounts, details = _corrected(figures, vendor, receipt_date, currency)
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select fields, problems, details, status from receipt where id = $1::uuid and removed_at is null for update", receipt_id)
        if row is None:
            raise LookupError(REMOVED)
        fields, held = json.loads(row["fields"]), json.loads(row["details"])
        if seen is not None and any(shown != (fields.get(name, {}).get("amount") or held.get(name) or "") for name, shown in seen.items()):
            raise Stale("These figures were changed since you saw them. Check them again.")
        changed, before = False, (held.get("vendor"), held.get("receipt_date"))
        for kind, amount in amounts.items():
            if amount == fields.get(kind, {}).get("amount"):
                continue
            changed = True
            if amount is None:
                fields.pop(kind, None)
            else:
                fields[kind] = {"amount": amount, "confidence": 100.0}
        held.update(details)
        problems, status = json.loads(row["problems"]), row["status"]
        if changed:
            problems = reconcile({kind: (Decimal(v["amount"]), v["confidence"]) for kind, v in fields.items()})
        if changed or before != (held.get("vendor"), held.get("receipt_date")):
            others = [p for p in problems if not p.startswith(TWICE)]
            twice = await _twice(conn, tenant_id, receipt_id, held, fields)
            if twice:
                others.append(twice)
            if changed or others != problems:
                problems, status = others, "needs_review" if others else "ok"
        await conn.execute("update receipt set fields = $2::jsonb, details = $3::jsonb, problems = $4::jsonb, status = $5, "
                           "confirmed_at = case when $5 = 'confirmed' then confirmed_at end where id = $1::uuid",
                           receipt_id, json.dumps(fields), json.dumps({k: v for k, v in held.items() if v}), json.dumps(problems), status)
    return await _get(app_db, tenant_id, receipt_id)


async def remove(app_db, tenant_id: str, receipt_id: str) -> None:
    """Take a receipt off the list. A copy already filed in Dropbox stays there, and giving the same file again reads it afresh."""
    async with app_db.tenant(tenant_id) as conn:
        if not await conn.fetchval("update receipt set removed_at = now() where id = $1::uuid and removed_at is null returning 1", receipt_id):
            raise LookupError(REMOVED)
        await conn.execute("delete from receipt_unfiled where receipt_id = $1::uuid", receipt_id)
        await conn.execute("delete from receipt_file where receipt_id = $1::uuid", receipt_id)


async def file(app_db, tenant_id: str, receipt_id: str) -> tuple[str, bytes]:
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select r.name, f.content from receipt r join receipt_file f on f.receipt_id = r.id where r.id = $1::uuid and r.removed_at is null", receipt_id)
    if row is None:
        raise LookupError("That file is not kept here. Upload the receipt again to keep it.")
    return row["name"], bytes(row["content"])


async def skipped(app_db, tenant_id: str) -> list[dict[str, Any]]:
    async with app_db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select id, name, reason, at from receipt_skipped where removed_at is null order by at desc limit 100")
    return [{"id": str(r["id"]), "name": r["name"], "reason": r["reason"], "at": r["at"].isoformat()} for r in rows]


async def dismiss(app_db, tenant_id: str, skipped_id: str) -> None:
    async with app_db.tenant(tenant_id) as conn:
        if not await conn.fetchval("update receipt_skipped set removed_at = now() where id = $1::uuid and removed_at is null returning 1", skipped_id):
            raise LookupError("no such file")


def _cannot_take(path: str, size: int) -> str | None:
    if not path.endswith(READABLE):
        return "This kind of file cannot be read. Send a PNG, JPEG, TIFF or PDF."
    return "It is over 5 MB." if size > MAX_BYTES else None


async def process_inbox(app_db, worker_db, tenant_id: str) -> dict[str, Any]:
    """Read what is new in the watched folder. The folder cursor moves only when every new file was dealt with, so a failed read is offered again."""
    dropbox = await tools.load(worker_db, tenant_id, "dropbox")
    if dropbox is None or await tools.load(worker_db, tenant_id, "textract") is None:
        return {"read": 0, "unreadable": 0, "already_read": 0, "skipped": 0, "skipped_files": []}
    client = Named("Dropbox", dropbox.client())
    count: dict[str, Any] = {"read": 0, "unreadable": 0, "already_read": 0, "skipped": 0, "skipped_files": []}
    unread: list[str] = []
    # the files already dealt with in a listing that is offered again, so what a person has removed since stays removed
    done: list[str] = list(dropbox.settings.get("done") or [])

    async def keep(key: str, value: Any) -> None:
        await tools.set_setting(app_db, tenant_id, "dropbox", key, value, of=dropbox)

    try:
        watcher_root = dropbox.values["inbox_folder"].rstrip("/").lower()
        watcher = FolderWatcher(client, dropbox.values["inbox_folder"].rstrip("/"), dropbox.settings.get("cursor"))
        try:
            listing = await outside.run("dropbox", watcher.poll)
        except ConflictError as exc:
            if exc.tag != "path":
                raise
            count["problem"] = "The folder to read is not there yet."
            await tools.set_problem(worker_db, dropbox, count["problem"])
            return count
        for entry in listing.entries:
            path = str(entry.get("path_lower") or "")
            if entry.get(".tag") not in ("file", "folder") or path == watcher_root:
                continue
            reason = "Folders inside the folder read are not opened. Put receipts straight into it." if entry[".tag"] == "folder" else _cannot_take(path, int(entry.get("size") or 0))
            shown = str(entry.get("name") or path)[:200]
            mark = "%s|%s" % (path, entry.get("rev") or entry.get("content_hash") or entry.get("server_modified") or entry.get("size"))
            if mark in done:
                continue
            async with app_db.tenant(tenant_id) as conn:
                if not await tools.still_connected(conn, dropbox):
                    break  # another folder was connected while this one was being read: nothing more of it is taken
            data = b""
            if not reason:
                try:
                    data = await outside.run("dropbox", client.download, path, max_bytes=MAX_BYTES)
                except ConflictError as exc:
                    # Dropbox answers 409 about this one file, so the others are still read. One renamed or removed since the listing is not named:
                    # its new name arrives by itself.
                    if "not_found" in str(exc):
                        continue
                    reason = "Dropbox would not hand this file over. Upload it here instead."
            if reason:
                count["skipped"] += 1
                count["skipped_files"].append({"name": shown, "reason": reason})
                async with app_db.tenant(tenant_id) as conn:
                    await conn.execute("insert into receipt_skipped (tenant_id, path, name, reason) values ($1::uuid, $2, $3, $4) on conflict (tenant_id, path) "
                                       "do update set name = excluded.name, reason = excluded.reason, at = now(), removed_at = null", tenant_id, path, shown, reason)
                done.append(mark)
                continue
            try:
                result = await read(app_db, worker_db, tenant_id, str(entry.get("name") or path), data, "dropbox")
            except ApiError as exc:
                if isinstance(exc, (AuthError, RateLimitedError)):
                    raise
                # the reader failed on this one file: the ones after it are still read, and the folder is offered again next time
                unread.append(shown)
                continue
            done.append(mark)
            count["already_read" if result.get("already_read") else "read" if result["readable"] else "unreadable"] += 1
        if unread:
            count["problem"] = ("Amazon Textract could not read %s just now. It is tried again the next time the folder is read." % ", ".join(unread))[:300]
            await keep("done", done)
            await tools.set_problem(worker_db, dropbox, count["problem"])
        else:
            watcher.commit(listing)
            await keep("cursor", watcher.cursor)
            await keep("done", [])
            await tools.set_problem(worker_db, dropbox, None)
    except Exception as exc:
        await keep("done", done)
        vendor = getattr(exc, "vendor", "Dropbox")
        said = why(vendor, exc, **({"replace": tools.dropbox_replace(dropbox.values)} if vendor == "Dropbox" else {}))
        # the clock reads the folder again every few minutes, so one that only needs waiting says so
        await tools.set_problem(worker_db, dropbox, ("The folder could not be read. %s%s" % (said, again(exc)))[:300])
        raise
    finally:
        client.close()
    return count
