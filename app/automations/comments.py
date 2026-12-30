"""Comments on a Meta Page sorted by the tenant's rules (app/orchestration/meta_page_comments.py).

Until a person turns automatic answering on, nothing is written to the Page: every comment the rules would reply to, hide or cannot settle waits in a queue with
the suggested action, and each write there is confirmed. With it on, the rules reply and hide by themselves and only the rest waits. Comments arrive by Meta's
webhook and by a sweep (a person's, or the clock's). What was done to a comment is claimed in `page_comment_action` first, so it is never answered twice.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Iterable

from app.automations import tools
from app.orchestration.meta_page_comments import LEAVE, CommentBot, CommentLedger, PageComment, ReplyRule, ReviewQueue, RuleSet, decide

log = logging.getLogger("hub")


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


def rules_from(raw: dict[str, Any]) -> RuleSet:
    def words(value: Any) -> tuple[str, ...]:
        if not isinstance(value, list) or not all(isinstance(w, str) for w in value):
            raise Refused("Keywords are a list of words or phrases.")
        return tuple(w.strip() for w in value if w.strip())

    replies = []
    for rule in raw.get("reply_rules") or []:
        if not isinstance(rule, dict) or not str(rule.get("name", "")).strip() or not str(rule.get("reply", "")).strip():
            raise Refused("A reply rule has a name, keywords and the reply.")
        replies.append(ReplyRule(str(rule["name"]).strip()[:60], words(rule.get("keywords") or []), str(rule["reply"]).strip()[:2000]))
    return RuleSet(tuple(replies), words(raw.get("hide_keywords") or []), words(raw.get("review_keywords") or []), bool(raw.get("hide_links", True)))


class _Writes:
    """Blocking writes to the database from the thread the bot runs in."""

    def __init__(self, app_db, tenant_id: str, loop):
        self.app_db, self.tenant_id, self.loop = app_db, tenant_id, loop

    def __call__(self, method: str, sql: str, *args: Any) -> Any:
        async def go():
            async with self.app_db.tenant(self.tenant_id) as conn:
                return await getattr(conn, method)(sql, *args)

        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(timeout=30)


class _Ledger(CommentLedger):
    def __init__(self, rows: dict[str, dict[str, Any]], write: _Writes):
        super().__init__()
        self._rows, self._write = rows, write

    def begin(self, comment_id: str, action: str) -> bool:
        if not super().begin(comment_id, action):
            return False
        return bool(self._write("fetchval", "insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do nothing returning 1",
                                self._write.tenant_id, "%s:%s" % (action, comment_id), json.dumps({"state": "pending"})))

    def finish(self, comment_id: str, action: str, state: str = "done", **fields: Any) -> None:
        super().finish(comment_id, action, state, **fields)
        self._write("execute", "insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do update set detail = excluded.detail, at = now()",
                    self._write.tenant_id, "%s:%s" % (action, comment_id), json.dumps({"state": state, **fields}))

    def release(self, comment_id: str, action: str) -> None:
        super().release(comment_id, action)
        self._write("execute", "delete from page_comment_action where key = $1", "%s:%s" % (action, comment_id))


class _Queue(ReviewQueue):
    def __init__(self, items: dict[str, dict[str, Any]], write: _Writes):
        super().__init__()
        self.items, self._write = items, write

    def add(self, comment: PageComment, reason: str) -> bool:
        if not super().add(comment, reason):
            return False
        self._write("execute", "insert into page_comment (tenant_id, comment_id, post_id, message, reason) values ($1::uuid, $2, $3, $4, $5) on conflict (tenant_id, comment_id) do nothing",
                    self._write.tenant_id, comment.id, comment.post_id, comment.message[:4000], reason[:300])
        return True

    def close(self, comment_id: str, how: str) -> None:
        super().close(comment_id, how)
        self._write("execute", "update page_comment set status = 'closed', closed_by = $2 where comment_id = $1", comment_id, how)


async def _bot(app_db, worker_db, tenant_id: str) -> tuple[CommentBot, bool]:
    page = await tools.need(worker_db, tenant_id, "meta_page")
    async with app_db.tenant(tenant_id) as conn:
        ledger = {r["key"]: json.loads(r["detail"]) for r in await conn.fetch("select key, detail from page_comment_action")}
        queue = {r["comment_id"]: {**dict(r), "created_at": None}
                 for r in await conn.fetch("select comment_id, post_id, message, reason, status, closed_by, created_at from page_comment")}
    write = _Writes(app_db, tenant_id, asyncio.get_running_loop())
    auto = bool(page.settings.get("auto"))
    bot = CommentBot(page.client(), rules_from(page.settings.get("rules") or {}), _Ledger(ledger, write), _Queue(queue, write))
    return bot, auto


def _handle(bot: CommentBot, auto: bool, comment: PageComment) -> str:
    """One comment: acted on when the tenant allows it, else queued with what the rules would do."""
    if auto:
        return bot.process(comment).status
    d = decide(comment, bot.rules, bot.client.page_id)
    if d.action == LEAVE:
        return "LEFT"
    if not bot.queue.add(comment, d.reason):
        return "ALREADY_DONE"
    bot.queue._write("execute", "update page_comment set suggested = $2, suggested_reply = $3 where comment_id = $1", comment.id, d.action.lower(), d.reply)
    return "QUEUED"


async def _take(app_db, worker_db, tenant_id: str, comments: Iterable[PageComment] | None) -> dict[str, Any]:
    bot, auto = await _bot(app_db, worker_db, tenant_id)

    def work():
        counts: dict[str, int] = {}
        found = comments
        if found is None:
            found = (c for post in list(bot.client.iter_posts()) if post.get("id") for c in bot.client.iter_comments(post["id"]))
        for comment in found:
            status = _handle(bot, auto, comment)
            counts[status] = counts.get(status, 0) + 1
        return counts

    try:
        return {"auto": auto, "outcomes": await asyncio.to_thread(work)}
    finally:
        bot.client.close()


async def sweep(app_db, worker_db, tenant_id: str) -> dict[str, Any]:
    """Every comment on the Page's feed. A rate limit or a refusal ends it and is said on the connection; the next sweep takes up the rest."""
    try:
        done = await _take(app_db, worker_db, tenant_id, None)
    except tools.NotConnected:
        raise
    except Exception as exc:
        await tools.set_problem(app_db, tenant_id, "meta_page", "The comments could not be read: %s" % exc)
        raise
    await tools.set_problem(app_db, tenant_id, "meta_page", None)
    return done


async def delivered(app_db, worker_db, tenant_id: str, comments: list[PageComment]) -> None:
    """The new comments of one webhook delivery."""
    await _take(app_db, worker_db, tenant_id, comments)


async def overview(app_db, tenant_id: str) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        settings = await conn.fetchval("select settings from tool_connection where tool = 'meta_page'")
        rows = await conn.fetch("select comment_id, message, reason, suggested, suggested_reply, created_at from page_comment where status = 'open' order by created_at limit 100")
        done = await conn.fetch("select key, detail, at from page_comment_action order by at desc limit 30")
    settings = json.loads(settings) if settings else {}
    return {"rules": settings.get("rules") or {}, "auto": bool(settings.get("auto")),
            "queue": [{**dict(r), "created_at": r["created_at"].isoformat()} for r in rows],
            "done": [{"action": r["key"].split(":", 1)[0], "comment_id": r["key"].split(":", 1)[1], "state": json.loads(r["detail"]).get("state"), "at": r["at"].isoformat()} for r in done]}


async def set_rules(app_db, tenant_id: str, rules: dict[str, Any], auto: bool, confirm: bool) -> dict[str, Any]:
    rules_from(rules)
    if auto and not confirm:
        raise Refused("Automatic answering writes to the Page without asking. Send confirm: true to turn it on.")
    await tools.set_setting(app_db, tenant_id, "meta_page", "rules", rules)
    await tools.set_setting(app_db, tenant_id, "meta_page", "auto", auto)
    return {"rules": rules, "auto": auto}


async def resolve(app_db, worker_db, tenant_id: str, comment_id: str, action: str, text: str | None, confirm: bool) -> dict[str, Any]:
    """A person's answer for a queued comment. A reply, a hide and a delete change the Page, so without `confirm` they are only described."""
    if action == "reply" and not (text or "").strip():
        raise Refused("A reply needs its text.")
    async with app_db.tenant(tenant_id) as conn:
        item = await conn.fetchrow("select status from page_comment where comment_id = $1", comment_id)
    if item is None:
        raise LookupError("no such comment")
    if item["status"] != "open":
        raise Refused("That comment was already dealt with.")
    if action != "leave" and not confirm:
        return {"dry_run": True, "would_write": {"comment_id": comment_id, "action": action, "text": text}}
    bot, _ = await _bot(app_db, worker_db, tenant_id)
    try:
        outcome = await asyncio.to_thread(bot.apply_review, comment_id, action, text)
    finally:
        bot.client.close()
    return {"dry_run": False, "status": outcome.status, "detail": outcome.detail}
