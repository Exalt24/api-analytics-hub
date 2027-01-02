"""Comments on a Meta Page sorted by the tenant's rules (app/orchestration/meta_page_comments.py).

Until a person turns automatic answering on, nothing is written to the Page: every comment the rules would reply to, hide or cannot settle waits in a queue with
the suggested action, and each write there is confirmed. With it on, the rules reply and hide by themselves and only the rest waits. Comments arrive by Meta's
webhook and by a sweep (a person's, or the clock's). What was done to a comment is claimed in `page_comment_action` first, so it is never answered twice. A write Meta refuses leaves the comment in the queue with why,
and what was replied or hidden stays listed, so a person can show a hidden comment again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any, Iterable

from app import outside
from app.automations import tools
from app.automations.words import AGAIN, again, passing, why
from app.orchestration.errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, RateLimitedError
from app.orchestration.meta_page_comments import HIDE, LEAVE, NO_RULE, REPLY, SAME_WORDS, CommentBot, CommentLedger, PageComment, ReplyRule, ReviewQueue, RuleSet, decide

log = logging.getLogger("hub")

#: Minutes a claimed reply with no result counts as still being sent, longer than the reads and the write behind it take when Meta is slow.
SENDING_MINUTES = 5


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


class Stale(Refused):
    """Refused because the page that asked is behind what is held now: it reads again before anything else is pressed."""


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
    def __init__(self, rows: dict[str, dict[str, Any]], write: _Writes, page: str):
        super().__init__()
        self._rows, self._write = rows, write
        #: the Page these were done on, so that another Page's are not offered once this one is replaced
        self._page = page
        #: comment id -> what was written about it, kept beside what was done so that it can be listed
        self.notes: dict[str, dict[str, Any]] = {}

    def begin(self, comment_id: str, action: str) -> bool:
        if not super().begin(comment_id, action):
            return False
        return bool(self._write("fetchval", "insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do nothing returning 1",
                                self._write.tenant_id, "%s:%s" % (action, comment_id), json.dumps({"state": "pending"})))

    def finish(self, comment_id: str, action: str, state: str = "done", **fields: Any) -> None:
        note = dict(self.notes.get(comment_id, {}))
        if action != REPLY or fields.get("adopted"):
            note.pop("reply", None)
        fields = {**note, **fields, "page": self._page}
        super().finish(comment_id, action, state, **fields)
        self._write("execute", "insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do update set detail = excluded.detail, at = now()",
                    self._write.tenant_id, "%s:%s" % (action, comment_id), json.dumps({"state": state, **fields}))

    def release(self, comment_id: str, action: str) -> None:
        super().release(comment_id, action)
        self._write("execute", "delete from page_comment_action where key = $1", "%s:%s" % (action, comment_id))


#: A comment is set to wait only while the Page it was read from is the one connected: connecting another closes what waits, and what a read
#: still going then finds does not come after it. `$6` and `$7` name the connection; `for share` makes the two take turns.
_WHILE_CONNECTED = "from tool_connection where tool = 'meta_page' and id = $6::uuid and account = $7 for share"


class _Queue(ReviewQueue):
    def __init__(self, items: dict[str, dict[str, Any]], write: _Writes, page: tools.Connected):
        super().__init__()
        self.items, self._write, self.page = items, write, page
        #: post id -> the post's first words, so that a waiting comment says what it is on
        self.posts: dict[str, str] = {}

    def add(self, comment: PageComment, reason: str) -> bool:
        if not super().add(comment, reason):
            return False
        self._write("execute", "insert into page_comment (tenant_id, comment_id, post_id, message, reason) select $1::uuid, $2, $3, $4, $5 " + _WHILE_CONNECTED
                    + " on conflict (tenant_id, comment_id) do nothing", self._write.tenant_id, comment.id, comment.post_id, comment.message[:4000], reason[:300], self.page.id, self.page.account)
        self.seen(comment)
        return True

    def replaced(self) -> bool:
        """Whether another Page, or none, has been connected since this one was loaded."""
        return not self._write("fetchval", "select 1 from tool_connection where tool = 'meta_page' and id = $1::uuid and account = $2", self.page.id, self.page.account)

    def seen(self, comment: PageComment) -> None:
        """What a person needs to answer it. A delivery that says less keeps what an earlier read said."""
        self._write("execute", "update page_comment set parent_id = coalesce($2, parent_id), author = coalesce($3, author), written_at = coalesce($4, written_at), "
                    "permalink = coalesce($5, permalink), post_message = coalesce($6, post_message), message = coalesce(nullif($7, ''), message) where comment_id = $1 and status = 'open'",
                    comment.id, comment.parent_id, comment.from_name, comment.created_time, comment.permalink, self.posts.get(comment.post_id or "") or None,
                    comment.message[:4000])

    def sort(self, comment_id: str, reason: str, suggested: str | None, reply: str | None) -> None:
        """A waiting comment judged again, by the rules as they are now."""
        self.items.get(comment_id, {}).update(reason=reason)
        self._write("execute", "update page_comment set reason = $2, suggested = $3, suggested_reply = $4 where comment_id = $1 and status = 'open'",
                    comment_id, reason[:300], suggested, reply)

    def close(self, comment_id: str, how: str) -> None:
        super().close(comment_id, how)
        self._write("execute", "update page_comment set status = 'closed', closed_by = $2 where comment_id = $1", comment_id, how)
        if how in (GONE, UNDER_DELETED):
            self.forget([comment_id])

    def forget(self, comment_ids: list[str]) -> None:
        """The words and the name of a comment that is no longer on the Page are not kept."""
        for statement in _FORGET:
            self._write("execute", statement, comment_ids, FORGOTTEN)


async def _bot(app_db, worker_db, tenant_id: str) -> tuple[CommentBot, bool]:
    """The bot for the Page connected now, and whether it may write by itself. `bot.queue.page` is that connection."""
    page = await tools.need(worker_db, tenant_id, "meta_page")
    async with app_db.tenant(tenant_id) as conn:
        ledger = {r["key"]: {**json.loads(r["detail"]), "fresh": r["fresh"]}
                  for r in await conn.fetch("select key, detail, at > now() - make_interval(mins => $1) as fresh from page_comment_action", SENDING_MINUTES)}
        queue = {r["comment_id"]: {**dict(r), "created_at": None}
                 for r in await conn.fetch("select comment_id, post_id, message, reason, status, closed_by, created_at from page_comment")}
    write = _Writes(app_db, tenant_id, asyncio.get_running_loop())
    auto = bool(page.settings.get("auto"))
    client = page.client()
    bot = CommentBot(client, rules_from(page.settings.get("rules") or {}), _Ledger(ledger, write, client.page_id), _Queue(queue, write, page))
    return bot, auto


#: Why a comment waits when the rules tried to write and were refused. It keeps saying so until a person deals with it.
_NOT_POSTED, _NOT_HIDDEN = "The automatic reply was not posted", "The comment was not hidden automatically"


def _sorted(d) -> tuple[str, str | None, str | None]:
    """Why a comment waits, what the rules would do with it and the reply they would post."""
    if d.reason == NO_RULE:
        return "no rule covers it", None, None
    return d.reason, d.action.lower(), d.reply


#: What a person reads when a write was refused, by what was being written.
_REFUSED = {"reply": "The reply was not posted", "hide": "The comment was not hidden", "delete": "The comment was not deleted", "unhide": "The comment was not shown again"}


#: The button behind each write a person presses.
_BUTTON = {"reply": "Post reply", "hide": "Hide it", "delete": "Delete it for good", "unhide": "Show it again"}
#: How a waiting comment says that a reply a person typed did not go. It is kept in the box, and nothing sends it or a rule's reply in its place.
_TYPED = _REFUSED["reply"]
#: How a waiting comment says that a reply of it may be on the Page already. No rule replaces those words, and no reply is sent by itself.
_MAYBE = ("the reply may or may not have been posted", "an earlier reply attempt has no visible result")


def _sentence(words: str) -> str:
    return words if words.endswith((".", "?", "!")) else words + "."


def _by_hand(action: str, words: str, waiting: bool) -> str:
    """What a person reads after a write of theirs that did not happen: nothing repeats a press, so it names the button and never promises another try."""
    # "Show it again" says its own "again"
    press = _BUTTON[action] if _BUTTON[action].endswith("again") else _BUTTON[action] + " again"
    return "%s: %s Nothing %s it by itself, so press %s%s." % (_REFUSED[action], _sentence(words), "sends" if action == "reply" else "tries", press,
                                                               " in a few minutes" if waiting else "")


def _meta(said: str) -> str:
    """Meta's words as kept in the ledger, without the status code this server puts in front of them."""
    return re.sub(r"^HTTP \d+: ", "", said)


def _queue_refused(bot: CommentBot, comment: PageComment, d, said: str) -> None:
    """A write the rules made was refused: the comment waits for a person, with why and with what the rules would have done."""
    lead = _NOT_POSTED if d.action == REPLY else _NOT_HIDDEN
    bot.queue._write("execute", "insert into page_comment (tenant_id, comment_id, post_id, message, reason, suggested, suggested_reply) select $1::uuid, $2, $3, $4, $5, $8, $9 " + _WHILE_CONNECTED
                     + " on conflict (tenant_id, comment_id) do update set reason = excluded.reason, suggested = excluded.suggested, suggested_reply = excluded.suggested_reply "
                     "where page_comment.status = 'open'",
                     bot.queue._write.tenant_id, comment.id, comment.post_id, comment.message[:4000], ("%s: %s" % (lead, said))[:300], bot.queue.page.id, bot.queue.page.account,
                     d.action.lower(), d.reply)


#: What stands where a removed comment's words were.
FORGOTTEN = "(removed from the Page)"
_FORGET = ("update page_comment set author = null, message = $2, suggested_reply = null where comment_id = any($1::text[])",
           "update page_comment_action set detail = detail || jsonb_build_object('message', $2::text) where substr(key, strpos(key, ':') + 1) = any($1::text[]) and detail ? 'message'")


async def removed(app_db, tenant_id: str, comment_ids: list[str]) -> None:
    """Meta says these comments were removed: each is taken off the waiting list and its words and name are erased, with the replies under it."""
    async with app_db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select comment_id from page_comment where comment_id = any($1::text[]) or parent_id = any($1::text[])", comment_ids)
        gone = sorted({r["comment_id"] for r in rows} | set(comment_ids))
        await conn.execute("update page_comment set status = 'closed', closed_by = $2 where comment_id = any($1::text[]) and status = 'open'", gone, GONE)
        for statement in _FORGET:
            await conn.execute(statement, gone, FORGOTTEN)


#: Why a waiting comment was closed without an answer: Meta no longer has it, or the one it replied to was deleted here.
GONE, UNDER_DELETED = "removed from the Page", "under a deleted comment"
#: The same for one the Page's people dealt with on Facebook itself.
ANSWERED, HIDDEN_THERE = "answered on the Page", "hidden on the Page"
#: Why a follow-up waits once the Page has written after it in the same thread: it may be answered already, so no reply is offered or sent by itself.
SINCE = "the Page has written in this thread since, so check before you answer"
#: How many waiting comments a read did not return are asked about, one at a time.
GONE_LOOKS = 50


#: Meta refuses one object with these (no permission for it); any other sign-in code, or the rate limit, would refuse every later call too.
ONE_OBJECT = (10, 200)


def _all_refused(err: ApiError) -> bool:
    return isinstance(err, RateLimitedError) or (isinstance(err, AuthError) and getattr(err, "code", None) not in ONE_OBJECT)


def _gone(bot: CommentBot, comment_id: str) -> bool:
    """Whether Meta says this comment does not exist. Any other refusal says nothing about it, so the comment stays."""
    try:
        bot.client.get_comment(comment_id)
    except ApiError as err:
        if _all_refused(err):
            raise
        return getattr(err, "code", None) == 100
    return False


def _now(bot: CommentBot, comment_id: str) -> PageComment | str | None:
    """The comment as Meta holds it, read after a write that got no answer: "gone" when Meta says there is none, None when it cannot be read."""
    try:
        return bot.client.get_comment(comment_id)
    except ApiError as err:
        return "gone" if not _all_refused(err) and getattr(err, "code", None) == 100 else None
    except OrchestrationError:
        return None


def _deleted(bot: CommentBot, comment_id: str) -> None:
    bot.ledger.finish(comment_id, "DELETE")
    # Meta removes the replies under a deleted comment with it
    bot.queue._write("execute", "update page_comment set status = 'closed', closed_by = $2 where parent_id = $1 and status = 'open'", comment_id, UNDER_DELETED)
    under = [row["comment_id"] for row in bot.queue._write("fetch", "select comment_id from page_comment where parent_id = $1", comment_id)]
    bot.queue.forget([comment_id, *under])


def _when(written: Any) -> float | None:
    """A comment's time: Meta's date and time, or the seconds a delivery carries. None when it says neither."""
    text = str(written or "")
    if re.fullmatch(r"\d{9,11}", text):
        return float(text)
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _page_wrote_after(bot: CommentBot, comment: PageComment, page_last: dict[str, float]) -> bool:
    """Whether this is a follow-up, not yet dealt with here, that would wait for a person and that the Page has written after in its thread."""
    at = _when(comment.created_time)
    if comment.from_id == bot.client.page_id or at is None or at >= page_last.get(comment.parent_id or "", 0.0):
        return False
    if any(bot.ledger.get(comment.id, mark) for mark in (REPLY, HIDE, "DELETE", "LEAVE", "BACK")):
        return False
    d = decide(comment, bot.rules, bot.client.page_id)
    return d.reason == NO_RULE or d.action not in (LEAVE, HIDE)


def _hold_since(bot: CommentBot, comment: PageComment) -> str:
    if bot.queue.items.get(comment.id, {}).get("status") == "open":
        bot.queue.seen(comment)
        bot.queue.sort(comment.id, SINCE, None, None)
        return "ALREADY_DONE"
    return "QUEUED" if bot.queue.add(comment, SINCE) else "ALREADY_DONE"


def _handle(bot: CommentBot, auto: bool, comment: PageComment) -> str:
    """One comment: acted on when the tenant allows it, else queued with what the rules would do."""
    # a person left it, showed it again or put it back: the rules do not act on it after that
    if (bot.ledger.get(comment.id, HIDE) or {}).get("state") == "unhidden" or any(bot.ledger.get(comment.id, mark) for mark in ("LEAVE", "BACK")):
        bot.queue.seen(comment)
        return "LEFT"
    d = decide(comment, bot.rules, bot.client.page_id)
    held = bot.queue.items.get(comment.id)
    if held and held.get("status") == "open":
        bot.queue.seen(comment)
        if str(held.get("reason") or "").startswith((_TYPED, *_MAYBE)):
            return "ALREADY_DONE"  # a person is answering this one in their own words, or has to look whether their reply is there
        refused = str(held.get("reason") or "").startswith((_NOT_POSTED, _NOT_HIDDEN))
        if held.get("reason") == SINCE:
            pass  # a later delivery of the same follow-up offers nothing to send either
        elif refused:
            # why it waits stays said; the reply offered follows the rules as they are now
            bot.queue.sort(comment.id, str(held["reason"]), *_sorted(d)[1:])
        elif d.reason == NO_RULE or d.action != LEAVE:
            bot.queue.sort(comment.id, *_sorted(d))
    if d.reason == NO_RULE and not any(bot.ledger.get(comment.id, action) for action in (REPLY, HIDE, "DELETE")):
        # a complaint no keyword covers must not vanish: a person reads it, in either mode
        if not bot.queue.add(comment, "no rule covers it"):
            return "ALREADY_DONE"
        return "QUEUED"
    if auto:
        bot.ledger.notes[comment.id] = {"message": comment.message[:4000], "reply": d.reply}
        out = bot.process(comment)
        held = bot.ledger.get(comment.id, d.action) if d.action in (REPLY, HIDE) else None
        done = out.status in ("REPLIED", "ADOPTED", "HIDDEN") or (out.status == "ALREADY_DONE" and (held or {}).get("state") == "done")
        if done and bot.queue.items.get(comment.id, {}).get("status") == "open":
            bot.queue.close(comment.id, "auto " + d.action.lower())
        elif out.status == "FAILED":
            # a write Meta refused is written down and not made again; one that never got as far as being made is offered to the next read
            coming = out.cause is not None and bot.ledger.get(comment.id, d.action) is None
            _queue_refused(bot, comment, d, why("Meta", out.cause) + (again(out.cause) if coming else "") if out.cause else _meta(out.detail))
        elif out.status == "ALREADY_DONE" and (held or {}).get("state") == "failed" and comment.id not in bot.queue.items:
            _queue_refused(bot, comment, d, _meta(str(held.get("error") or "")))
        return out.status
    if d.action == LEAVE:
        return "LEFT"
    if not bot.queue.add(comment, d.reason):
        return "ALREADY_DONE"
    bot.queue._write("execute", "update page_comment set suggested = $2, suggested_reply = $3 where comment_id = $1", comment.id, d.action.lower(), d.reply)
    return "QUEUED"


async def _take(bot: CommentBot, auto: bool, comments: Iterable[PageComment] | None) -> dict[str, Any]:
    def work():
        counts: dict[str, int] = {}
        found = comments
        #: what Meta refused while reading; what was read before and after it is still handled, and then it is said
        refused: ApiError | None = None
        if found is None:
            found, posts = [], []
            try:
                for post in bot.client.iter_posts():
                    if post.get("id"):
                        posts.append(post)
            except ApiError as err:
                refused = err
            bot.queue.posts = {str(post["id"]): str(post.get("message") or "")[:200] for post in posts}
            for post in posts:
                try:
                    for comment in bot.client.iter_comments(post["id"]):
                        found.append(comment)
                except ApiError as err:
                    refused = err
                    if _all_refused(err):
                        break  # every later call would be refused too; a refusal of this post alone leaves the others to be read
        seen: set[str] = set()
        statuses: dict[str, str] = {}
        #: what was waiting before this read, and what the read says was dealt with on Facebook
        waited = {i for i, held in bot.queue.items.items() if held.get("status") == "open"}
        dealt: dict[str, str] = {}
        found = list(found)
        #: thread -> when the Page last wrote in it, by what this read holds
        page_last: dict[str, float] = {}
        for comment in found:
            at = _when(comment.created_time)
            # a delivery gives a comment made directly on a post the post as its parent, and that is not a thread
            if comment.from_id == bot.client.page_id and comment.parent_id and comment.parent_id != comment.post_id and at is not None:
                page_last[comment.parent_id] = max(at, page_last.get(comment.parent_id, at))
        for comment in found:
            if bot.queue.replaced():
                return counts  # nothing more is answered, hidden or set to wait for a Page that is no longer the one connected
            seen.add(comment.id)
            status = _hold_since(bot, comment) if _page_wrote_after(bot, comment, page_last) else _handle(bot, auto, comment)
            statuses[comment.id] = status
            counts[status] = counts.get(status, 0) + 1
            if comment.is_hidden:
                dealt[comment.id] = HIDDEN_THERE
            if comment.from_id == bot.client.page_id and comment.parent_id:
                dealt[comment.parent_id] = ANSWERED
        for comment_id, how in dealt.items():
            if bot.queue.items.get(comment_id, {}).get("status") != "open":
                continue
            bot.queue.close(comment_id, how)
            if comment_id in waited:
                counts["ANSWERED"] = counts.get("ANSWERED", 0) + 1
            elif statuses.get(comment_id) == "QUEUED":
                counts["QUEUED"] -= 1  # never waited: it was dealt with before this read found it
        # a delivery of the Page's own reply names only that reply, so the follow-ups already waiting in its thread are marked from what is stored
        for thread, last in page_last.items():
            for row in bot.queue._write("fetch", "select comment_id, written_at, reason from page_comment where parent_id = $1 and status = 'open'", thread):
                at = _when(row["written_at"])
                if at is not None and at < last and not str(row["reason"]).startswith((_NOT_POSTED, _NOT_HIDDEN)):
                    bot.queue.sort(row["comment_id"], SINCE, None, None)
        if comments is None and not (refused is not None and _all_refused(refused)):
            # a whole read: what waits and was not returned is asked about, and taken off the list when Meta no longer has it
            unread = [i for i, held in bot.queue.items.items() if held.get("status") == "open" and i not in seen]
            for comment_id in unread[:GONE_LOOKS]:
                if _gone(bot, comment_id):
                    bot.queue.close(comment_id, GONE)
                    counts["GONE"] = counts.get("GONE", 0) + 1
        if refused is not None:
            raise refused
        return counts

    try:
        return {"auto": auto, "outcomes": await outside.run("meta_page", work)}
    finally:
        bot.client.close()


async def sweep(app_db, worker_db, tenant_id: str) -> dict[str, Any]:
    """Every comment on the Page's feed. A rate limit ends the reading and a post that cannot be read is passed over; what was read is handled, and the refusal is said on the connection."""
    bot, auto = await _bot(app_db, worker_db, tenant_id)
    try:
        done = await _take(bot, auto, None)
    except Exception as exc:
        await tools.set_problem(worker_db, bot.queue.page, "The comments could not be read: %s%s" % (_sentence(why("Meta", exc)), again(exc)))
        raise
    await tools.set_problem(worker_db, bot.queue.page, None)
    return done


async def delivered(app_db, worker_db, tenant_id: str, comments: list[PageComment]) -> None:
    """The new comments of one webhook delivery."""
    bot, auto = await _bot(app_db, worker_db, tenant_id)
    await _take(bot, auto, comments)


#: How many waiting comments are listed at once, and how many when all are asked for.
LISTED, ALL_LISTED = 100, 2000


#: When a waiting comment was written: Meta's time as it was sent (a date and time, or seconds from a delivery), else when it was first read.
_WRITTEN = (r"case when written_at ~ '^\d{4}-\d\d-\d\dT' then written_at::timestamptz "
            r"when written_at ~ '^\d{9,11}$' then to_timestamp(written_at::bigint) else created_at end")


async def overview(app_db, tenant_id: str, everything: bool = False) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        settings = await conn.fetchval("select settings from tool_connection where tool = 'meta_page'")
        # one a person put back comes first, so that it can be seen; then the newest written
        rows = await conn.fetch("select comment_id, message, reason, suggested, suggested_reply, author, written_at, permalink, post_message, created_at from page_comment c "
                                "where status = 'open' order by exists (select 1 from page_comment_action a where a.key = 'BACK:' || c.comment_id) desc, "
                                + _WRITTEN + " desc, comment_id limit $1", ALL_LISTED if everything else LISTED)
        waiting = await conn.fetchval("select count(*) from page_comment where status = 'open'")
        done = await conn.fetch("select a.key, a.detail, a.at, c.message, c.author, c.written_at, c.post_message from page_comment_action a left join page_comment c "
                                "on c.comment_id = split_part(a.key, ':', 2) where a.key not like 'BACK:%' "
                                "and coalesce('page ' || (a.detail->>'page') = (select account from tool_connection where tool = 'meta_page'), true) order by a.at desc limit 30")
    settings = json.loads(settings) if settings else {}
    listed = []
    for r in done:
        action, comment_id = r["key"].split(":", 1)
        detail = json.loads(r["detail"])
        listed.append({"action": action, "comment_id": comment_id, "state": detail.get("state"), "at": r["at"].isoformat(), "message": detail.get("message") or r["message"],
                       "author": r["author"], "written_at": r["written_at"], "post_message": r["post_message"],
                       "reply": detail.get("reply"), "error": _meta(detail["error"]) if detail.get("error") else None})
    return {"rules": settings.get("rules") or {}, "auto": bool(settings.get("auto")), "queue": [{**dict(r), "created_at": r["created_at"].isoformat()} for r in rows], "waiting": waiting, "done": listed}


async def set_rules(app_db, tenant_id: str, rules: dict[str, Any], auto: bool, confirm: bool) -> dict[str, Any]:
    parsed = rules_from(rules)
    if auto and not confirm:
        raise Refused("Automatic answering writes to the Page without asking. Send confirm: true to turn it on.")
    await tools.set_setting(app_db, tenant_id, "meta_page", "rules", rules)
    await tools.set_setting(app_db, tenant_id, "meta_page", "auto", auto)
    # the comments already waiting are judged by the new rules at once; nothing is written to the Page here
    async with app_db.tenant(tenant_id) as conn:
        for row in await conn.fetch("select comment_id, post_id, parent_id, message, reason from page_comment where status = 'open'"):
            if row["reason"] == SINCE or row["reason"].startswith((_TYPED, *_MAYBE)):
                continue
            refused = row["reason"].startswith((_NOT_POSTED, _NOT_HIDDEN))
            d = decide(PageComment(id=row["comment_id"], post_id=row["post_id"], parent_id=row["parent_id"], message=row["message"], from_id=None), parsed, "-")
            if not refused and d.reason != NO_RULE and d.action == LEAVE:
                continue
            reason, suggested, reply = _sorted(d)
            if refused:
                # another try is coming only while the rules may still write this reply by themselves
                reason = row["reason"] if auto and d.action == REPLY and d.reason != NO_RULE else row["reason"].removesuffix(AGAIN)
            await conn.execute("update page_comment set reason = $2, suggested = $3, suggested_reply = $4 where comment_id = $1", row["comment_id"], reason[:300], suggested, reply)
    return {"rules": rules, "auto": auto}


#: How the bot starts the detail of a reply that posted although the answer to it was lost.
_LOST = "the answer was lost"


async def _left_alone(app_db, tenant_id: str, comment_id: str) -> dict[str, Any]:
    """Leaving a comment changes nothing on the Page, so with no Page connected it is still taken off the list and recorded as left."""
    async with app_db.tenant(tenant_id) as conn:
        message = await conn.fetchval("update page_comment set status = 'closed', closed_by = 'leave' where comment_id = $1 and status = 'open' returning message", comment_id)
        await conn.execute("insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do update set detail = excluded.detail, at = now()",
                           tenant_id, "LEAVE:%s" % comment_id, json.dumps({"state": "done", "message": message or ""}))
    return {"dry_run": False, "done": True, "status": "LEFT", "detail": "decided by a person", "message": "Comment left as it is."}


async def resolve(app_db, worker_db, tenant_id: str, comment_id: str, action: str, text: str | None, confirm: bool) -> dict[str, Any]:
    """A person's answer for a queued comment. A reply, a hide and a delete change the Page, so without `confirm` they are only described."""
    if action == "reply" and not (text or "").strip():
        raise Refused("A reply needs its text.")
    async with app_db.tenant(tenant_id) as conn:
        item = await conn.fetchrow("select status from page_comment where comment_id = $1", comment_id)
    if item is None:
        raise LookupError("no such comment")
    if item["status"] != "open":
        raise Stale("That comment was already dealt with.")
    if action != "leave" and not confirm:
        return {"dry_run": True, "would_write": {"comment_id": comment_id, "action": action, "text": text}}
    if action == "leave" and await tools.load(worker_db, tenant_id, "meta_page") is None:
        return await _left_alone(app_db, tenant_id, comment_id)
    bot, _ = await _bot(app_db, worker_db, tenant_id)
    message = bot.queue.items.get(comment_id, {}).get("message") or ""
    bot.ledger.notes[comment_id] = {"message": message, "reply": text if action == "reply" else None}

    def work():
        out = bot.apply_review(comment_id, action, text)
        if out.status == "DELETED":
            _deleted(bot, comment_id)
        elif out.status == "LEFT":
            bot.ledger.finish(comment_id, "LEAVE")
        elif action == "reply" and out.status == "ADOPTED":
            # the Page's reply is there: sent just now with its answer lost, these words sent before, or written on Facebook before this one
            bot.queue.close(comment_id, "reply" if out.detail.startswith((_LOST, SAME_WORDS)) else ANSWERED)
        gone = out.status == "FAILED" and getattr(out.cause, "code", None) == 100 and _gone(bot, comment_id)
        if gone:
            bot.queue.close(comment_id, GONE)
        return out, gone

    def lost_delete(exc: OrchestrationError) -> dict[str, Any]:
        """A delete that got no usable answer: the comment is read, since it may be gone."""
        found = _now(bot, comment_id)
        if found == "gone":
            _deleted(bot, comment_id)
            bot.queue.close(comment_id, "delete")
            return {"dry_run": False, "done": True, "status": "DELETED", "detail": str(exc), "message": "Comment deleted."}
        if found is None:
            return {"dry_run": False, "done": False, "status": "UNKNOWN", "detail": str(exc),
                    "message": "Meta did not answer, so the comment may or may not have been deleted. Look at it on the Page before you press Delete it for good again."}
        return {"dry_run": False, "done": False, "status": "FAILED", "detail": str(exc), "message": _by_hand(action, why("Meta", exc), passing(exc))}

    try:
        outcome, gone = await outside.run("meta_page", work)
    except OrchestrationError as exc:  # a delete Meta refused: the comment is as it was and stays in the queue
        if action == "delete" and passing(exc) and not isinstance(exc, RateLimitedError):
            return await outside.run("meta_page", lost_delete, exc)
        return {"dry_run": False, "done": False, "status": "FAILED", "detail": str(exc), "message": _by_hand(action, why("Meta", exc), passing(exc))}
    finally:
        bot.client.close()
    if gone:
        return {"dry_run": False, "done": True, "status": "GONE", "detail": outcome.detail, "message": "Taken off the list, since that comment is no longer on the Page."}
    if action == "reply" and outcome.status == "ADOPTED":
        if outcome.detail.startswith(_LOST):
            said = "Reply posted."
        elif outcome.detail.startswith(SAME_WORDS):
            said = "Your reply is on the Page already, so it was not sent a second time. Taken off the list."
        else:
            said = "Your reply was not sent, since a reply from this Page was already there. Taken off the list."
        return {"dry_run": False, "done": True, "status": "ADOPTED", "detail": outcome.detail, "message": said}
    if action == "reply" and outcome.status in ("FAILED", "DEFERRED"):
        words = (why("Meta", outcome.cause) if outcome.cause else _meta(outcome.detail)) if outcome.status == "FAILED" else "Meta asked us to wait."
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update page_comment set reason = $2, suggested = null, suggested_reply = $3 where comment_id = $1 and status = 'open'",
                               comment_id, "%s: %s Your words are kept in the box." % (_TYPED, _sentence(words)[:230]), text)
    if action == "reply" and outcome.status == "UNKNOWN":
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update page_comment set reason = $2, suggested = null, suggested_reply = $3 where comment_id = $1 and status = 'open'",
                               comment_id, _MAYBE[0] + ", since Meta did not answer. Look on the Page before you send it again.", text)
    held = bot.ledger.get(comment_id, action.upper()) or {}
    done = outcome.status in ("REPLIED", "HIDDEN", "DELETED", "LEFT") or (action == "hide" and outcome.status == "ALREADY_DONE" and held.get("state") == "done")
    return {"dry_run": False, "done": done, "status": outcome.status, "detail": outcome.detail, "message": _said(action, outcome, done)}


def _said(action: str, outcome, done: bool) -> str:
    """What became of a person's answer, in words."""
    if outcome.status == "FAILED":
        return _by_hand(action, why("Meta", outcome.cause) if outcome.cause else _meta(outcome.detail), passing(outcome.cause))
    if done:
        return {"reply": "Reply posted.", "hide": "Comment hidden.", "delete": "Comment deleted.", "leave": "Comment left as it is."}[action]
    if outcome.status == "DEFERRED":
        if action == "hide" and isinstance(outcome.cause, OutcomeUnknown):
            return "Meta did not answer, so the comment may or may not have been hidden. Look at it on the Page, or press Hide it again: hiding it twice does no harm."
        return _by_hand(action, "Meta asked us to wait.", True)
    if outcome.status == "SENDING":
        return "A reply to this comment was started a moment ago and has no result yet, so yours was not sent. Try again in a few minutes."
    if outcome.status == "UNKNOWN":
        return "The reply may or may not have been posted. Look at the comment on the Page before sending it again."
    if action == "reply":
        return "Not posted: this comment was already answered. Your reply was not sent."
    return "Not done: this comment is being worked on."


async def reopen(app_db, tenant_id: str, comment_id: str) -> dict[str, Any]:
    """A comment a person left, or showed again, waits for an answer once more. Nothing is written to the Page, and the rules do not act on it."""
    leave, hide = "LEAVE:%s" % comment_id, "%s:%s" % (HIDE, comment_id)
    async with app_db.tenant(tenant_id) as conn:
        held = {r["key"]: json.loads(r["detail"]) for r in await conn.fetch("select key, detail from page_comment_action where key = any($1::text[])", [leave, hide])}
        shown = (held.get(hide) or {}).get("state") == "unhidden"
        if leave not in held and not shown:
            raise LookupError("that comment is not one you left or showed again")
        message = str((held.get(leave) or held.get(hide) or {}).get("message") or "")
        reason = "you put it back" if leave in held else "hidden, then shown again"
        # one the rules hid by themselves never waited, so it has no row yet
        await conn.execute("insert into page_comment (tenant_id, comment_id, message, reason) values ($1::uuid, $2, $3, $4) "
                           "on conflict (tenant_id, comment_id) do update set status = 'open', closed_by = null, reason = excluded.reason, suggested = null, suggested_reply = null",
                           tenant_id, comment_id, message[:4000], reason)
        await conn.execute("delete from page_comment_action where key = any($1::text[])", [leave, hide])
        await conn.execute("insert into page_comment_action (tenant_id, key, detail) values ($1::uuid, $2, $3::jsonb) on conflict (tenant_id, key) do nothing",
                           tenant_id, "BACK:%s" % comment_id, json.dumps({"state": "done"}))
    return {"done": True, "message": "It waits in the list again."}


async def unhide(app_db, worker_db, tenant_id: str, comment_id: str, confirm: bool) -> dict[str, Any]:
    """Show again a comment the hub hid. The rules do not hide it a second time."""
    async with app_db.tenant(tenant_id) as conn:
        held = await conn.fetchval("select detail from page_comment_action where key = $1", "%s:%s" % (HIDE, comment_id))
    if held is None or json.loads(held).get("state") != "done":
        raise LookupError("that comment is not one the hub has hidden")
    if not confirm:
        return {"dry_run": True, "would_write": {"comment_id": comment_id, "action": "unhide"}}
    bot, _ = await _bot(app_db, worker_db, tenant_id)
    try:
        await outside.run("meta_page", bot.client.hide, comment_id, False)
    except OrchestrationError as exc:
        found = await outside.run("meta_page", _now, bot, comment_id) if isinstance(exc, OutcomeUnknown) else None
        if not isinstance(found, PageComment) or found.is_hidden:
            if isinstance(exc, OutcomeUnknown) and found is None:
                return {"dry_run": False, "done": False,
                        "message": "Meta did not answer, so the comment may or may not be shown again. Look at it on the Page, or press Show it again: showing it twice does no harm."}
            return {"dry_run": False, "done": False, "message": _by_hand("unhide", why("Meta", exc), passing(exc))}
    finally:
        bot.client.close()
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update page_comment_action set detail = detail || '{\"state\": \"unhidden\"}'::jsonb, at = now() where key = $1", "%s:%s" % (HIDE, comment_id))
    return {"dry_run": False, "done": True, "message": "The comment is shown again."}
