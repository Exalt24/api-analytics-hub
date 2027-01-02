"""Page comment automation for the Meta Graph API: read the comments on a Page's posts, reply, hide or delete one, decide by rule which to do, and take comments from the Page `feed` webhook.

Written from the pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10; the sources page is docs/COMMERCE_TOOLS_SOURCES.md). What they say, and what this does about it:
  * `GET /{page-id}/feed` lists a Page's posts, "a maximum of 100 feed posts with the limit field", paged by `paging.cursors.after`. `GET /{object-id}/comments` lists comments on a post or on a comment;
    `filter=stream` returns "all-level comments in chronological order", "useful for comment moderation tools", where the default `toplevel` leaves replies out. The listing is paged the same way.
  * `POST /{object-id}/comments` with `message` creates a comment (a reply when the object is a comment) and answers `{"id": ...}`; it needs the `pages_manage_engagement` permission and a Page token.
    `POST /{comment-id}` with `is_hidden` hides it ("Only applicable to Page comments") and answers `{"success": true}`; `DELETE /{comment-id}` answers `{"success": true}`.
  * Error codes the comment page lists: 100 invalid parameter, 190 invalid token, 200 permissions, 368 "deemed abusive or otherwise disallowed", 613 and 80001 "too many calls to this Page account. Wait a bit".
    Codes 4, 17, 32 and 613 are the throttle codes of the rate limit pages; the wait comes from `estimated_time_to_regain_access` (minutes) when the usage header names it.
  * Webhooks: the verification request is a GET with `hub.mode=subscribe`, `hub.challenge` and `hub.verify_token`, answered with the challenge once the token matches. A notification is a POST with
    `X-Hub-Signature-256: sha256={signature}`, "a SHA256 signature using the payload and your app's App Secret", and "Your endpoint should respond to all Event Notifications with 200 OK". Updates "are
    aggregated and sent in a batch with a maximum of 1000", a failed update is retried "over the next 36 hours", and "Your server should handle deduplication in these cases".
  * UNSTATED by the saved pages: the shape of a `feed` change's `value` (the page says only "Describes nearly all changes to a Page's feed"), so the receiver reads the commonly seen fields (`item`, `verb`,
    `comment_id`, `post_id`, `parent_id`, `message`, `from`, `created_time`) defensively and the stand-in serves that shape as its own choice; the read fields `message`, `from`, `created_time` and
    `is_hidden` of a comment (the saved Comment page lists neither); any idempotency key for a reply (so a reply is never resent, and `CommentBot` looks at the comment's replies before it posts);
    the status of a 100 on a comment that is already deleted (a delete that got a 100 is settled by reading the comment).

NEVER A REPEAT REPLY, in three layers: the ledger takes a comment before the reply is sent and keeps it; the comment's own replies are read for one from this Page before a reply is posted (a reply made by an
earlier run, or one whose answer was lost, is adopted instead of repeated); and a reply whose outcome is unknown is never resent, it goes to the review queue for a person.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import httpx

from app.connectors.meta_creatives import read_usage_any
from app.words import APOSTROPHES

from . import http
from .errors import ApiError, AuthError, OrchestrationError, OutcomeUnknown, RateLimitedError, UnreadableAnswer
from .meta_ads_write import AUTH_CODES, DEFAULT_BASE, DEFAULT_VERSION, THROTTLE_CODES, error_code
from .webhook import MAX_BODY, Reply

#: The throttle codes of the rate limit pages plus 80001, "too many calls to this Page account".
PAGE_THROTTLE_CODES = frozenset(THROTTLE_CODES | {80001})
MAX_PAGES = 100
POST_FIELDS = "id,message,created_time"
COMMENT_FIELDS = "id,message,created_time,from,parent,is_hidden,can_comment,permalink_url"

REPLY, HIDE, REVIEW, LEAVE = "REPLY", "HIDE", "REVIEW", "LEAVE"
NO_RULE = "no rule applies"
#: How the detail of an ADOPTED reply starts when the words found on the Page are the ones that were about to be sent.
SAME_WORDS = "these words are on the Page already"


@dataclass(frozen=True)
class PageComment:
    id: str
    post_id: str | None
    parent_id: str | None  #: None for a comment made directly on the post
    message: str
    from_id: str | None
    created_time: str | None = None
    is_hidden: bool = False
    from_name: str | None = None
    permalink: str | None = None


def parse_comment(raw: Mapping[str, Any], post_id: str | None = None) -> PageComment:
    parent = raw.get("parent")
    sender = raw.get("from")
    return PageComment(
        id=str(raw.get("id") or ""), post_id=post_id, parent_id=str(parent["id"]) if isinstance(parent, dict) and parent.get("id") else None,
        message=raw.get("message") if isinstance(raw.get("message"), str) else "", from_id=str(sender["id"]) if isinstance(sender, dict) and sender.get("id") else None,
        created_time=raw.get("created_time") if isinstance(raw.get("created_time"), str) else None, is_hidden=raw.get("is_hidden") is True,
        from_name=str(sender["name"]) if isinstance(sender, dict) and sender.get("name") else None,
        permalink=raw.get("permalink_url") if isinstance(raw.get("permalink_url"), str) else None)


# --------------------------------------------------------------------------------------------- the Graph client
class MetaPageClient:
    """The reads and writes on a Page's comments. The token is a Page access token; it is sent as `access_token` and never shown by `repr`."""

    def __init__(self, page_token: str, page_id: str, base_url: str = DEFAULT_BASE, *, version: str = DEFAULT_VERSION, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 4, max_wait: float = 60.0, timeout: float = 30.0, usage_ceiling: float = 90.0):
        if not page_token or not page_id:
            raise ValueError("a Page token and a Page id are required")
        self._token, self.page_id = page_token, str(page_id)
        self._client = httpx.Client(base_url="%s/%s" % (base_url.rstrip("/"), version), transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait, self._ceiling = sleep, max_retries, max_wait, usage_ceiling
        #: (highest utilisation percent, minutes until access returns) from the last answer's usage headers.
        self.last_usage: tuple[float | None, float | None] = (None, None)

    def __repr__(self) -> str:
        return "MetaPageClient(page=%s)" % self.page_id

    def close(self) -> None:
        self._client.close()

    # -- plumbing
    @staticmethod
    def _is_throttled(response: httpx.Response) -> bool:
        if response.status_code < 400:
            return False
        code, _ = error_code(response.text)
        return code in PAGE_THROTTLE_CODES

    @staticmethod
    def _wait_for(response: httpx.Response) -> float | None:
        _, minutes = read_usage_any(response)
        return minutes * 60.0 if minutes else None

    def _pace(self) -> None:
        """"When the limit has been reached, stop making API calls": at or above the ceiling, wait the named time, or hand the wait back when it is longer than this client may sleep."""
        level, regain = self.last_usage
        if level is None or level < self._ceiling:
            return
        wait = (regain or 1.0) * 60.0
        if wait > self._max_wait:
            raise RateLimitedError(wait, ["usage is at %.0f percent of the limit" % level])
        self._sleep(wait)
        self.last_usage = (None, None)

    def _call(self, method: str, path: str, *, form: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._pace()
        kwargs: dict[str, Any] = {}
        if method in ("GET", "DELETE"):
            kwargs["params"] = {**(params or {}), "access_token": self._token}
        else:
            kwargs["data"] = {**(form or {}), "access_token": self._token}
        try:
            response = http.send(self._client, method, path, sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait, rate_limited=self._is_throttled,
                                 wait_from=self._wait_for, **kwargs)
        except RateLimitedError:
            raise
        except ApiError as err:
            code, sub = error_code(err.body)
            if code in AUTH_CODES:
                refused = AuthError(err.status, err.messages)
                refused.code = code  # type: ignore[attr-defined]
                raise refused from err
            err.code, err.subcode = code, sub  # type: ignore[attr-defined]
            raise
        self.last_usage = read_usage_any(response)
        try:
            body = response.json()
        except ValueError as exc:
            raise UnreadableAnswer(response.status_code, ["the answer is not JSON"]) from exc
        if not isinstance(body, dict):
            raise UnreadableAnswer(response.status_code, ["the answer is not an object"])
        return body

    def _pages(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            body = self._call("GET", path, params=params)
            yield from (row for row in body.get("data") or [] if isinstance(row, dict))
            paging = body.get("paging") if isinstance(body.get("paging"), dict) else {}
            after = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
            if not after or after in seen:
                return
            seen.add(after)
            params = {**params, "after": after}
        raise ApiError(200, ["%s never ended after %d pages" % (path, MAX_PAGES)])

    # -- reads
    def iter_posts(self, limit: int = 100) -> Iterator[dict[str, Any]]:
        yield from self._pages("/%s/feed" % self.page_id, {"fields": POST_FIELDS, "limit": min(max(limit, 1), 100)})

    def iter_comments(self, object_id: str, *, all_levels: bool = True, limit: int = 100) -> Iterator[PageComment]:
        """The comments on a post (every level with `all_levels`, "stream") or the replies to a comment."""
        post_id = object_id
        for raw in self._pages("/%s/comments" % object_id, {"fields": COMMENT_FIELDS, "filter": "stream" if all_levels else "toplevel", "limit": min(max(limit, 1), 100)}):
            yield parse_comment(raw, post_id)

    def get_comment(self, comment_id: str) -> PageComment:
        return parse_comment(self._call("GET", "/%s" % comment_id, params={"fields": COMMENT_FIELDS}))

    def own_reply(self, comment_id: str) -> PageComment | None:
        """A reply to this comment written by this Page, or None."""
        for reply in self.iter_comments(comment_id, all_levels=False):
            if reply.from_id == self.page_id:
                return reply
        return None

    # -- writes
    def reply(self, comment_id: str, message: str) -> str:
        """POST /{comment-id}/comments. Never resent after a 5xx or a lost answer (the pages name no idempotency key): that is OutcomeUnknown."""
        if not message or not message.strip():
            raise ValueError("a reply needs text")
        body = self._call("POST", "/%s/comments" % comment_id, form={"message": message})
        if not body.get("id"):
            raise ApiError(200, ["the answer holds no comment id"])
        return str(body["id"])

    def hide(self, comment_id: str, hidden: bool = True) -> None:
        body = self._call("POST", "/%s" % comment_id, form={"is_hidden": "true" if hidden else "false"})
        if body.get("success") is not True:
            raise ApiError(200, ["hiding %s was not confirmed (no success: true)" % comment_id])

    def delete(self, comment_id: str) -> None:
        """DELETE /{comment-id}. A DELETE is resent after a lost answer, and the resend of an applied delete answers 100, so a 100 is settled by reading the comment: gone is the wanted end state."""
        try:
            body = self._call("DELETE", "/%s" % comment_id)
        except ApiError as err:
            if getattr(err, "code", None) != 100 or isinstance(err, (AuthError, RateLimitedError)):
                raise
            try:
                self.get_comment(comment_id)
            except ApiError as again:
                if getattr(again, "code", None) == 100:
                    return
                raise
            raise
        if body.get("success") is not True:
            raise ApiError(200, ["deleting %s was not confirmed (no success: true)" % comment_id])


# --------------------------------------------------------------------------------------------- the rule layer
def normalise(text: str) -> str:
    """Casefolded NFKC text with the invisible format characters removed (a zero width space inside a word would otherwise hide it from a keyword) and the spaces collapsed."""
    # the apostrophe first: NFKC turns the acute accent some keyboards type into a space and a mark
    text = unicodedata.normalize("NFKC", (text or "").translate(APOSTROPHES))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _has(text: str, words: tuple[str, ...]) -> str | None:
    for word in words:
        w = normalise(word)
        if w and re.search(r"(?<!\w)%s(?!\w)" % re.escape(w), text):
            return word
    return None


_LINK = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(com|net|ph|xyz|top|link|me|co)/)")


@dataclass(frozen=True)
class ReplyRule:
    name: str
    keywords: tuple[str, ...]
    reply: str


@dataclass(frozen=True)
class RuleSet:
    """What to do with a comment, from keyword and intent lists. A keyword matches a whole word or phrase, not part of a word."""

    reply_rules: tuple[ReplyRule, ...] = ()
    hide_keywords: tuple[str, ...] = ()
    #: Topics a person must read: a refund demand, a legal threat, a safety claim. A match here is never auto-answered.
    review_keywords: tuple[str, ...] = ()
    hide_links: bool = True


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    rule: str | None = None
    reply: str | None = None


def decide(comment: PageComment, rules: RuleSet, page_id: str) -> Decision:
    """REPLY, HIDE, REVIEW or LEAVE for one comment. Anything the rules cannot settle alone is REVIEW, never a guess."""
    if comment.from_id == page_id:
        return Decision(LEAVE, "written by this Page")
    if comment.is_hidden:
        return Decision(LEAVE, "already hidden")
    text = normalise(comment.message)
    if not text:
        return Decision(REVIEW, "no text to judge (a photo, a sticker or an emptied comment)")
    nested = comment.parent_id is not None and comment.parent_id != comment.post_id
    bad = _has(text, rules.hide_keywords) or ("a link" if rules.hide_links and _LINK.search(text) else None)
    risky = _has(text, rules.review_keywords)
    if bad and risky:
        return Decision(REVIEW, "matches a hide rule (%s) and a review topic (%s)" % (bad, risky))
    if bad:
        return Decision(HIDE, "matches a hide rule (%s)" % bad, rule="hide")
    if risky:
        return Decision(REVIEW, "review topic: %s" % risky)
    matched = [r for r in rules.reply_rules if _has(text, r.keywords)]
    if len(matched) > 1:
        return Decision(REVIEW, "two intents: %s" % ", ".join(r.name for r in matched))
    if matched:
        if nested:
            return Decision(REVIEW, "an intent (%s) inside a reply thread" % matched[0].name, rule=matched[0].name)
        return Decision(REPLY, "intent %s" % matched[0].name, rule=matched[0].name, reply=matched[0].reply)
    if "?" in comment.message:
        return Decision(REVIEW, "a question no rule covers")
    return Decision(LEAVE, NO_RULE)


# --------------------------------------------------------------------------------------------- ledger and queue
class CommentLedger:
    """What this bot already did to each comment, kept in memory or in a JSON file. `begin` takes a comment once; a second `begin` on it answers False."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self._rows: dict[str, dict[str, Any]] = json.loads(self._path.read_text("utf-8")) if self._path and self._path.exists() else {}

    def _save(self) -> None:
        if self._path:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._rows, sort_keys=True), "utf-8")
            tmp.replace(self._path)

    def get(self, comment_id: str, action: str) -> dict[str, Any] | None:
        return self._rows.get("%s:%s" % (action, comment_id))

    def begin(self, comment_id: str, action: str) -> bool:
        key = "%s:%s" % (action, comment_id)
        if key in self._rows:
            return False
        self._rows[key] = {"state": "pending"}
        self._save()
        return True

    def finish(self, comment_id: str, action: str, state: str = "done", **fields: Any) -> None:
        self._rows["%s:%s" % (action, comment_id)] = {"state": state, **fields}
        self._save()

    def release(self, comment_id: str, action: str) -> None:
        self._rows.pop("%s:%s" % (action, comment_id), None)
        self._save()

    def count(self, action: str, state: str = "done") -> int:
        return sum(1 for k, v in self._rows.items() if k.startswith(action + ":") and v.get("state") == state)


class ReviewQueue:
    """Comments a person decides. `add` is idempotent by comment id, so a sweep run twice never queues one twice."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self.items: dict[str, dict[str, Any]] = json.loads(self._path.read_text("utf-8")) if self._path and self._path.exists() else {}

    def _save(self) -> None:
        if self._path:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, sort_keys=True), "utf-8")
            tmp.replace(self._path)

    def add(self, comment: PageComment, reason: str) -> bool:
        if comment.id in self.items:
            return False
        self.items[comment.id] = {"comment_id": comment.id, "post_id": comment.post_id, "message": comment.message, "reason": reason, "status": "open"}
        self._save()
        return True

    def open_items(self) -> list[dict[str, Any]]:
        return [i for i in self.items.values() if i["status"] == "open"]

    def close(self, comment_id: str, how: str) -> None:
        if comment_id not in self.items:
            raise KeyError(comment_id)
        self.items[comment_id]["status"] = "closed"
        self.items[comment_id]["closed_by"] = how
        self._save()


# --------------------------------------------------------------------------------------------- the bot
@dataclass
class Outcome:
    comment_id: str
    action: str
    status: str  #: REPLIED, ADOPTED (a reply of ours was already there), HIDDEN, QUEUED, LEFT, ALREADY_DONE, SENDING, UNKNOWN, FAILED, PLANNED, DEFERRED
    detail: str = ""
    cause: Exception | None = field(default=None, compare=False)  #: what refused a FAILED write


@dataclass
class SweepResult:
    outcomes: list[Outcome] = field(default_factory=list)
    #: Set when a rate limit ended the sweep early; the next sweep takes up the rest, because nothing it skipped was claimed.
    stopped_by: str | None = None

    def count(self, status: str) -> int:
        return sum(1 for o in self.outcomes if o.status == status)


class CommentBot:
    def __init__(self, client: MetaPageClient, rules: RuleSet, ledger: CommentLedger | None = None, queue: ReviewQueue | None = None, *, dry_run: bool = False):
        self.client, self.rules, self.dry_run = client, rules, dry_run
        self.ledger = ledger if ledger is not None else CommentLedger()
        self.queue = queue if queue is not None else ReviewQueue()

    def process(self, comment: PageComment) -> Outcome:
        d = decide(comment, self.rules, self.client.page_id)
        if d.action == LEAVE:
            return Outcome(comment.id, LEAVE, "LEFT", d.reason)
        if d.action == REVIEW:
            if self.dry_run:
                return Outcome(comment.id, REVIEW, "PLANNED", d.reason)
            return Outcome(comment.id, REVIEW, "QUEUED" if self.queue.add(comment, d.reason) else "ALREADY_DONE", d.reason)
        if d.action == HIDE:
            return self._hide(comment, d)
        return self._reply(comment, d)

    def _hide(self, comment: PageComment, d: Decision) -> Outcome:
        if self.dry_run:
            return Outcome(comment.id, HIDE, "PLANNED", d.reason)
        taken = self.ledger.get(comment.id, HIDE)
        # a claim still pending is a hide cut off before its answer was written down: hiding twice ends the same, so it is made again
        if taken is not None and taken.get("state") != "pending":
            return Outcome(comment.id, HIDE, "ALREADY_DONE", "this comment was already taken")
        if taken is None and not self.ledger.begin(comment.id, HIDE):
            return Outcome(comment.id, HIDE, "ALREADY_DONE", "this comment was already taken")
        try:
            self.client.hide(comment.id)
        except RateLimitedError as err:
            self.ledger.release(comment.id, HIDE)  # a throttled request was not applied
            return Outcome(comment.id, HIDE, "DEFERRED", str(err))
        except OutcomeUnknown as err:
            # no answer is not a no: the comment is read, and one that shows hidden was hidden
            try:
                shown = self.client.get_comment(comment.id).is_hidden
            except OrchestrationError:
                shown = False
            if not shown:
                # Hiding is the same end state when repeated, so an unknown outcome is settled by hiding again on the next sweep.
                self.ledger.release(comment.id, HIDE)
                return Outcome(comment.id, HIDE, "DEFERRED", str(err), err)
        except ApiError as err:
            self.ledger.finish(comment.id, HIDE, "failed", error=str(err))
            return Outcome(comment.id, HIDE, "FAILED", str(err), err)
        self.ledger.finish(comment.id, HIDE)
        return Outcome(comment.id, HIDE, "HIDDEN", d.reason)

    def _reply(self, comment: PageComment, d: Decision) -> Outcome:
        assert d.reply
        if self.dry_run:
            return Outcome(comment.id, REPLY, "PLANNED", d.reason)
        taken = self.ledger.get(comment.id, REPLY)
        if taken is not None and taken.get("state") not in ("pending", "unknown"):
            return Outcome(comment.id, REPLY, "ALREADY_DONE", "this comment was already answered")
        if taken is None and not self.ledger.begin(comment.id, REPLY):
            return Outcome(comment.id, REPLY, "ALREADY_DONE", "this comment was already taken")
        try:
            existing = self.client.own_reply(comment.id)
        except RateLimitedError as err:
            if taken is None:
                self.ledger.release(comment.id, REPLY)
            return Outcome(comment.id, REPLY, "DEFERRED", str(err))
        except ApiError as err:
            if taken is None:
                self.ledger.release(comment.id, REPLY)
            return Outcome(comment.id, REPLY, "FAILED", str(err), err)
        if existing is not None:
            if normalise(existing.message) == normalise(d.reply):  # these very words, such as from a run cut off after Meta took them
                self.ledger.finish(comment.id, REPLY, reply_id=existing.id)
                return Outcome(comment.id, REPLY, "ADOPTED", "%s: %s" % (SAME_WORDS, existing.id))
            self.ledger.finish(comment.id, REPLY, reply_id=existing.id, adopted=True)
            return Outcome(comment.id, REPLY, "ADOPTED", "a reply from this Page was already there: %s" % existing.id)
        if taken is not None and taken.get("fresh"):  # claimed moments ago: another run may still be sending it, so nothing is known yet
            return Outcome(comment.id, REPLY, "SENDING", "a reply to this comment was started moments ago")
        if taken is not None:  # a pending or unknown row from an earlier run, and no reply of ours on the comment: a person decides
            self.ledger.finish(comment.id, REPLY, "unknown")
            self.queue.add(comment, "an earlier reply attempt has no visible result")
            return Outcome(comment.id, REPLY, "UNKNOWN", "an earlier attempt left no reply; not resent")
        try:
            reply_id = self.client.reply(comment.id, d.reply)
        except RateLimitedError as err:
            self.ledger.release(comment.id, REPLY)  # throttled, so not applied
            return Outcome(comment.id, REPLY, "DEFERRED", str(err))
        except OutcomeUnknown as err:
            try:
                existing = self.client.own_reply(comment.id)
            except OrchestrationError:
                existing = None
            if existing is not None:
                self.ledger.finish(comment.id, REPLY, reply_id=existing.id, adopted=True)
                return Outcome(comment.id, REPLY, "ADOPTED", "the answer was lost but the reply exists: %s" % existing.id)
            self.ledger.finish(comment.id, REPLY, "unknown")
            self.queue.add(comment, "the reply may or may not have been posted, since Meta did not answer")
            return Outcome(comment.id, REPLY, "UNKNOWN", str(err))
        except ApiError as err:
            self.ledger.finish(comment.id, REPLY, "failed", error=str(err))
            return Outcome(comment.id, REPLY, "FAILED", str(err), err)
        self.ledger.finish(comment.id, REPLY, reply_id=reply_id, rule=d.rule)
        return Outcome(comment.id, REPLY, "REPLIED", d.reason)

    def apply_review(self, comment_id: str, action: str, text: str | None = None) -> Outcome:
        """A person's answer for a queued comment: reply (with their text), hide, delete or leave. The same guards apply, except that a person may try again what
        was refused or never confirmed. A reply that was not sent leaves the comment in the queue, so what was typed is not thrown away."""
        item = self.queue.items.get(comment_id)
        if item is None:
            raise KeyError(comment_id)
        comment = PageComment(comment_id, item.get("post_id"), None, item.get("message", ""), None)
        kind = {"hide": HIDE, "reply": REPLY}.get(action)
        held = self.ledger.get(comment_id, kind) if kind else None
        if held is not None and held.get("state") in (("failed", "unknown", "pending", "unhidden") if kind == HIDE else ("failed", "unknown")):
            self.ledger.release(comment_id, kind)  # hiding twice ends the same; a reply is looked for on the Page before it is sent
        if action == "hide":
            out = self._hide(comment, Decision(HIDE, "decided by a person"))
        elif action == "reply":
            if not text:
                raise ValueError("a reply needs the person's text")
            out = self._reply(comment, Decision(REPLY, "decided by a person", reply=text))
        elif action == "delete":
            self.client.delete(comment_id)
            out = Outcome(comment_id, "DELETE", "DELETED", "decided by a person")
        elif action == "leave":
            out = Outcome(comment_id, LEAVE, "LEFT", "decided by a person")
        else:
            raise ValueError("action must be reply, hide, delete or leave")
        unsent = action == "reply" and out.status in ("ADOPTED", "ALREADY_DONE", "SENDING", "UNKNOWN")
        if out.status not in ("DEFERRED", "FAILED") and not unsent:
            self.queue.close(comment_id, action)
        return out

    def sweep(self, post_ids: list[str] | None = None) -> SweepResult:
        """Read the comments on the given posts (default: every post on the feed) and process each. A rate limit ends the sweep early and says so."""
        result = SweepResult()
        try:
            posts = post_ids if post_ids is not None else [p["id"] for p in self.client.iter_posts() if p.get("id")]
            for post_id in posts:
                for comment in self.client.iter_comments(post_id):
                    result.outcomes.append(self.process(comment))
        except RateLimitedError as err:
            result.stopped_by = str(err)
        return result


# --------------------------------------------------------------------------------------------- the webhook receiver
def sign(app_secret: str, body: bytes) -> str:
    """The value of X-Hub-Signature-256 for a body."""
    return "sha256=" + hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_signature(body: bytes, app_secret: str, header: str | None) -> bool:
    if not header or not header.startswith("sha256=") or not app_secret:
        return False
    return hmac.compare_digest(sign(app_secret, body), header)


def _when(value: Any) -> str | None:
    """A delivery gives the time as seconds; a read gives it as a date and time. Both are kept the second way."""
    if not value:
        return None
    text = str(value)
    if not text.isdigit():
        return text
    return datetime.fromtimestamp(int(text), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


def comment_from_change(entry_id: str | None, value: Mapping[str, Any]) -> PageComment | None:
    """A PageComment from one `feed` change, or None when the change is not a new comment."""
    if value.get("item") != "comment" or value.get("verb") != "add" or not value.get("comment_id"):
        return None
    sender = value.get("from") if isinstance(value.get("from"), dict) else {}
    parent = value.get("parent_id")
    return PageComment(id=str(value["comment_id"]), post_id=str(value["post_id"]) if value.get("post_id") else None,
                       parent_id=str(parent) if parent else None, message=value.get("message") if isinstance(value.get("message"), str) else "",
                       from_id=str(sender["id"]) if sender.get("id") else None, created_time=_when(value.get("created_time")))


class MetaWebhookReceiver:
    """Answers the verification GET, and takes notifications: the signature over the raw bytes first, then each new comment once, 200 only when every one was handled (or already had been)."""

    def __init__(self, app_secret: str, verify_token: str, handler: Callable[[PageComment], None], removed: Callable[[str], None] | None = None):
        self.app_secret, self.verify_token, self.handler = app_secret, verify_token, handler
        #: told the id of each comment Meta says was removed
        self.removed = removed
        self.claimed: set[str] = set()
        self.refused: list[str] = []
        self.failures = 0

    def verify(self, query: Mapping[str, str]) -> Reply:
        token = query.get("hub.verify_token") or ""
        if query.get("hub.mode") == "subscribe" and hmac.compare_digest(token, self.verify_token) and "hub.challenge" in query:
            return Reply(200, {"Content-Type": "text/plain"}, query["hub.challenge"].encode("utf-8"))
        self.refused.append("bad_verification")
        return Reply(403)

    def handle(self, headers: Mapping[str, str], body: bytes) -> Reply:
        h = {k.lower(): v for k, v in headers.items()}
        if len(body) > MAX_BODY:
            self.refused.append("too_large")
            return Reply(413)
        if not verify_signature(body, self.app_secret, h.get("x-hub-signature-256")):
            self.refused.append("bad_signature")
            return Reply(401)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.refused.append("malformed")
            return Reply(400)
        if not isinstance(payload, dict) or not isinstance(payload.get("entry", []), list):
            self.refused.append("malformed")
            return Reply(400)
        if payload.get("object") != "page":
            return Reply(200)
        failed = False
        for entry in payload.get("entry", []):
            changes = entry.get("changes") if isinstance(entry, dict) else None
            for change in changes if isinstance(changes, list) else []:
                value = change.get("value") if isinstance(change, dict) and change.get("field") == "feed" else None
                if self.removed and isinstance(value, dict) and value.get("item") == "comment" and value.get("verb") == "remove" and value.get("comment_id"):
                    self.removed(str(value["comment_id"]))
                    continue
                comment = comment_from_change(entry.get("id"), value) if isinstance(value, dict) else None
                if comment is None or comment.id in self.claimed:
                    continue
                self.claimed.add(comment.id)
                try:
                    self.handler(comment)
                except Exception:  # noqa: BLE001 - a failed handler asks Meta to send the batch again, whatever went wrong
                    self.claimed.discard(comment.id)
                    self.failures += 1
                    failed = True
        return Reply(500 if failed else 200)
