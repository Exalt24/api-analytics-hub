"""The monthly report by email, for the accounts that switched it on (migrations/036, the Reports page).

Run once a day. For each account whose day has come, it builds the deck of the month that has just ended (the same claim as POST /api/reports/monthly, so a deck is
built once), mails it and marks the run delivered. An account with more than one store gets one deck for each in the same message; a store whose deck cannot be built is
named in the message and on the Reports page. A month already delivered, by this job or by another scheduler, is not sent again. A send that fails is left unmarked
and tried again the next day, and what stopped it is kept for the Reports page (migrations/039); one account's failure does not stop the others.

MAIL IS PLAIN SMTP from the environment: SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM, and SMTP_SECURITY of starttls (the default), ssl, or none
(accepted for a server on this machine only, since it would send the password in the clear).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, timedelta
from email.message import EmailMessage
from typing import Callable, Mapping, Sequence

import asyncpg

from app import outside
from app.db import Database
from app.report.monthly import ReportError, month_bounds
from app.report.runs import RunInProgress, build, claim, mark_keys_delivered
from app.report.service import PAID_PLATFORMS, STORE_PLATFORMS, load_inputs, month_stores, span_words

log = logging.getLogger("hub")

PPTX = ("application", "vnd.openxmlformats-officedocument.presentationml.presentation")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


class MailNotSet(Exception):
    """The environment does not say how to send mail."""


class MaybeSent(Exception):
    """The message was handed to the mail server and the line ended before it answered: it may well have arrived."""


@dataclass(frozen=True)
class Outcome:
    tenant_id: str
    month: str
    #: sent, already_sent, busy, failed, or unsure (the mail server went quiet after taking the message)
    state: str
    detail: str = ""


def month_before(today: date) -> str:
    return (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def month_name(month: str) -> str:
    return "%s %s" % (MONTHS[int(month[5:]) - 1], month[:4])


def smtp_sender(env: Mapping[str, str] | None = None) -> Callable[[EmailMessage], None]:
    env = os.environ if env is None else env
    host, sender = env.get("SMTP_HOST", ""), env.get("SMTP_FROM", "")
    if not host or not sender:
        raise MailNotSet("set SMTP_HOST and SMTP_FROM (and usually SMTP_USER and SMTP_PASSWORD)")
    security = env.get("SMTP_SECURITY", "starttls")
    if security not in ("starttls", "ssl", "none"):
        raise MailNotSet("SMTP_SECURITY is starttls, ssl or none")
    if security == "none" and host not in ("127.0.0.1", "localhost", "::1"):
        raise MailNotSet("SMTP_SECURITY=none is for a mail server on this machine only")
    port = int(env.get("SMTP_PORT") or (465 if security == "ssl" else 587))
    user, password = env.get("SMTP_USER", ""), env.get("SMTP_PASSWORD", "")

    def send(message: EmailMessage, before_data: Callable[[], None] | None = None) -> None:
        del message["From"]
        message["From"] = sender
        context = ssl.create_default_context()
        client = smtplib.SMTP_SSL(host, port, timeout=30, context=context) if security == "ssl" else smtplib.SMTP(host, port, timeout=30)
        handed: list[bool] = []
        data = client.data

        def hand_over(body):
            if before_data is not None:
                before_data()
            handed.append(True)
            return data(body)

        client.data = hand_over
        try:
            if security == "starttls":
                client.starttls(context=context)
            if user:
                client.login(user, password)
            try:
                client.send_message(message)
            except (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused):
                raise  # the server answered: it did not take the message
            except OSError as exc:
                if not handed:
                    raise
                raise MaybeSent(type(exc).__name__) from exc
        finally:
            # a goodbye that fails after the message was taken must not read as "not sent"
            with contextlib.suppress(OSError):
                client.quit()
            client.close()

    # the caller can be told the moment the message itself is handed over, after the connection and the login
    send.tells_when_handing_over = True
    return send


def report_mail(*, to: str, account: str, month: str, decks: Sequence[tuple[str | None, bytes]], left_out: Sequence[str] = ()) -> EmailMessage:
    """`decks` is one deck for each store, with the store's name when there are several. `left_out` is a sentence for each store that has none."""
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = "%s: report for %s" % (account, month_name(month))
    attached = "as a slide deck" if len(decks) == 1 and decks[0][0] is None else "as one slide deck for each store (%s)" % ", ".join(str(label) for label, _ in decks)
    message.set_content("".join(("The monthly report of %s for %s is attached %s.\n\n" % (account, month_name(month), attached),
                                 "".join(line + "\n\n" for line in left_out),
                                 "It is sent because the monthly email is switched on for this account on its Reports page.")))
    names: set[str] = set()
    for number, (label, deck) in enumerate(decks, 1):
        name = "monthly_report_%s.pptx" % month
        if label is not None:
            name = "monthly_report_%s_%s.pptx" % (month, re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_") or "store")
        if name in names:
            name = name.replace(".pptx", "_%d.pptx" % number)
        names.add(name)
        message.add_attachment(deck, maintype=PPTX[0], subtype=PPTX[1], filename=name)
    return message


def plain_reason(exc: Exception, month: str) -> str:
    """What stopped a report, for the person who switched the email on: no class names and none of the report stage's own words."""
    if isinstance(exc, ReportError):
        text = str(exc)
        if "nothing to report" in text:
            return "nothing was synced for %s" % month_name(month)
        if "currenc" in text:
            return "the sales of that month are held in more than one currency"
        if "no active" in text:
            return "no store is connected to this account"
        return "the stored figures could not be made into a report"
    if isinstance(exc, (OSError, smtplib.SMTPException)):
        return "the mail server could not be reached or did not accept the message"
    return "something went wrong on the server"


async def _note_problem(db: Database, tenant_id: str, month: str, problem: str | None) -> None:
    """Keep, or clear, what the Reports page says about the last send. A database without migration 039 keeps nothing."""
    try:
        async with db.tenant(tenant_id) as conn:
            await conn.execute("update report_schedule set problem_month = $1, problem = $2", None if problem is None else month, problem)
    except asyncpg.UndefinedColumnError:
        pass


async def send_due(db: Database, worker_db: Database, send: Callable[[EmailMessage], None], *, today: date) -> list[Outcome]:
    """Send last month's report to every account that is due today. `db` is the request role, `worker_db` the role that may read every account's schedule."""
    async with worker_db.unscoped() as conn:
        switched_on = await conn.fetch("select tenant_id, email, day_of_month from report_schedule where enabled order by tenant_id")
    month = month_before(today)
    done: list[Outcome] = []
    for row in switched_on:
        tenant_id = str(row["tenant_id"])
        try:
            months = await _owed(db, tenant_id, month, row["day_of_month"])
        except Exception:  # noqa: BLE001  this account's earlier months are looked for again tomorrow, and the others are still sent
            log.exception("owed reports not read", extra={"event": "report_owed_unread", "tenant_id": tenant_id})
            months = []
        if row["day_of_month"] <= today.day:
            months.append(month)
        if months:
            done.extend(await _send_months(db, tenant_id, row["email"], months, send, today))
    return done


#: how many months back a report that never went out is still tried
OWED_MONTHS = 3


async def _owed(db: Database, tenant_id: str, month: str, day_of_month: int) -> list[str]:
    """The months before `month` whose report never went out, oldest first: tried and failed, or fallen due while the email was on with no run to try it (the server
    was down, say). A mail fault or an outage at the end of a month would otherwise drop it for good."""
    first = date(int(month[:4]), int(month[5:]), 1)
    earlier: list[date] = []
    for _ in range(OWED_MONTHS):
        first = (first - timedelta(days=1)).replace(day=1)
        earlier.append(first)
    async with db.tenant(tenant_id) as conn:
        rows = await conn.fetch("select month, bool_or(delivered_at is not null) as delivered, bool_or(idempotency_key like 'schedule:%') as tried from report_run "
                                "where month >= $1 and month < $2 group by month", "%04d-%02d" % (first.year, first.month), month)
        # the day the setting was last saved: a month due before it was not promised by this setting
        since = await conn.fetchval("select updated_at::date from report_schedule where enabled")
    runs = {r["month"]: r for r in rows}
    owed = []
    for start in reversed(earlier):
        name = "%04d-%02d" % (start.year, start.month)
        due = (start + timedelta(days=32)).replace(day=day_of_month)
        run = runs.get(name)
        if run is not None and run["delivered"]:
            continue
        if (run is not None and run["tried"]) or (since is not None and since <= due):
            owed.append(name)
    return owed


async def _said_before(db: Database, tenant_id: str, sent_earlier: set[str]) -> tuple[str, str] | None:
    """What an earlier run kept about a report that went out, for a month this run found already sent."""
    try:
        async with db.tenant(tenant_id) as conn:
            row = await conn.fetchrow("select problem_month, problem from report_schedule")
    except Exception:  # noqa: BLE001  the page then says only what failed
        return None
    if row is None or row["problem_month"] not in sent_earlier:
        return None
    head, found, tail = (row["problem"] or "").partition("for three months. ")
    said = tail if found else head
    return (row["problem_month"], said) if " went out" in said else None


def _did_not_go_out(stuck: list[tuple[str, str]], today: date) -> tuple[str, str]:
    """One sentence for each reason, naming the months it held back. It is kept under the oldest of them."""
    months: dict[str, list[str]] = {}
    for month, reason in stuck:
        months.setdefault(reason, []).append(month_name(month))
    said = ["The %s %s did not go out on %s: %s." % (names[0] if len(names) == 1 else "%s and %s" % (", ".join(names[:-1]), names[-1]),
                                                     "report" if len(names) == 1 else "reports", today.isoformat(), reason) for reason, names in months.items()]
    return stuck[0][0], " ".join([*said, "The server tries again every day, for three months."])


async def _send_months(db: Database, tenant_id: str, email: str, months: list[str], send: Callable[[EmailMessage], None], today: date) -> list[Outcome]:
    """Each month due for one account, and then what the Reports page says about them: every month that failed, or else what there was to say about one that went."""
    done: list[Outcome] = []
    stuck: list[tuple[str, str]] = []
    note: tuple[str, str | None] | None = None
    for month in months:
        failed: Exception | None = None
        try:
            outcome = await _send_one(db, tenant_id, email, month, send, today)
        except RunInProgress:
            outcome = Outcome(tenant_id, month, "busy")
        except ReportError as exc:
            outcome, failed = Outcome(tenant_id, month, "failed", str(exc)), exc
        except (OSError, smtplib.SMTPException) as exc:
            outcome, failed = Outcome(tenant_id, month, "failed", "the mail server: %s" % type(exc).__name__), exc
        except Exception as exc:  # noqa: BLE001  whatever else went wrong is this account's failure, and the next one is still sent
            outcome, failed = Outcome(tenant_id, month, "failed", type(exc).__name__), exc
        done.append(outcome)
        if failed is not None:
            stuck.append((month, plain_reason(failed, month)))
        elif outcome.state in ("sent", "unsure"):
            # a later month with nothing to say does not take away what an earlier one in this run had
            if outcome.detail or note is None or note[1] is None:
                note = (month, outcome.detail or None)
    problem = _did_not_go_out(stuck, today) if stuck else None
    if problem and not (note and note[1]):
        note = await _said_before(db, tenant_id, {o.month for o in done if o.state == "already_sent"}) or note
    # a month that cannot go out does not hide what there is to say about one that went
    said = problem or note
    if problem and note and note[1]:
        said = (note[0], "%s %s" % (problem[1], note[1]))
    if said is not None:
        try:
            await _note_problem(db, tenant_id, *said)
        except Exception:  # noqa: BLE001  the outcome stands and the next account is still sent; the job's own output has it
            log.exception("the report problem could not be kept", extra={"event": "report_problem_unsaved", "tenant_id": tenant_id})
    return done


async def _read_to(conn, connection_id, end: date, today: date) -> date | None:
    """The last day a store was read in full, when that leaves days of the month before `end` unread; None when the month was read to its end."""
    until = await conn.fetchval("select max(least(finished_at::date, window_end + 1)) from sync_run where connection_id = $1 and status in ('succeeded', 'partial')", connection_id)
    return until - timedelta(days=1) if until is not None and until < min(end, today - timedelta(days=1)) else None


async def behind(conn, month: str, today: date, said: list[str]) -> list[str]:
    """One line for each store or ad account not read in full to the end of `month`: the deck only marks the days missing, and only a person can
    reconnect it. A first unread day of yesterday or later is a sync that has not had its turn yet. An account `said` names already is not named twice."""
    end = (date(int(month[:4]), int(month[5:]), 1) + timedelta(days=32)).replace(day=1)
    rows = await conn.fetch(
        "select coalesce(c.display_name, c.external_account) as label, max(least(r.finished_at::date, r.window_end + 1)) as until "
        "from platform_connection c join sync_run r on r.connection_id = c.id and r.status in ('succeeded', 'partial') "
        "where c.status <> 'revoked' and c.platform = any($1::text[]) group by c.id "
        "having max(least(r.finished_at::date, r.window_end + 1)) < least($2::date, $3::date) order by 1",
        list(STORE_PLATFORMS) + list(PAID_PLATFORMS), end, today - timedelta(days=1))
    lines = []
    for r in rows:
        if any(r["label"] in line for line in said):
            continue
        last = r["until"] - timedelta(days=1)
        lines.append("%s was last read in full for %d %s, so the %s figures are missing days. Reconnect it and run a sync."
                     % (r["label"], last.day, last.strftime("%B"), month_name(month).split(" ")[0]))
    return lines


def _may_have_gone(month: str, today: date) -> str:
    return ("The %s report may have gone out on %s: the mail server stopped answering, or the job was stopped, before it was recorded as sent. "
            "It is not sent again by itself, so ask whether it arrived." % (month_name(month), today.isoformat()))


async def _sending(db: Database, tenant_id: str, keys: list[str], on: bool) -> None:
    """Mark the runs as being handed to the mail server, or take the mark off. A database without migration 071 keeps no mark."""
    try:
        async with db.tenant(tenant_id) as conn:
            await conn.execute("update report_run set sending_at = case when $2 then now() end where idempotency_key = any($1::text[]) and delivered_at is null", keys, on)
    except asyncpg.UndefinedColumnError:
        pass


async def _hand_to_mail(db: Database, tenant_id: str, keys: list[str], send: Callable[..., None], message: EmailMessage) -> None:
    """Send, with the runs marked from the moment the message is handed over: a job stopped while the mail server is still being reached leaves no mark, so the
    next run sends it."""
    if not getattr(send, "tells_when_handing_over", False):
        await _sending(db, tenant_id, keys, True)
        send(message)
        return
    loop = asyncio.get_running_loop()
    await outside.run("mail", send, message, lambda: asyncio.run_coroutine_threadsafe(_sending(db, tenant_id, keys, True), loop).result(timeout=30))


async def _half_sent(db: Database, tenant_id: str, month: str) -> list[str]:
    try:
        async with db.tenant(tenant_id) as conn:
            return [r["idempotency_key"] for r in await conn.fetch(
                "select idempotency_key from report_run where month = $1 and idempotency_key like 'schedule:%' and status = 'done' and sending_at is not null and delivered_at is null", month)]
    except asyncpg.UndefinedColumnError:
        return []


async def _send_one(db: Database, tenant_id: str, email: str, month: str, send: Callable[[EmailMessage], None], today: date) -> Outcome:
    key = "schedule:%s:%s" % (tenant_id, month)
    async with db.tenant(tenant_id) as lock:
        # held until the run is marked, so two copies of the job cannot both get past the check below
        if not await lock.fetchval("select pg_try_advisory_xact_lock(hashtextextended($1, 0))", key):
            return Outcome(tenant_id, month, "busy")
        if await lock.fetchval("select exists (select 1 from report_run where month = $1 and delivered_at is not null)", month):
            return Outcome(tenant_id, month, "already_sent")
        half = await _half_sent(db, tenant_id, month)
        if half:
            # a job stopped between handing the report over and writing that down: sending it again could put a second copy in the client's inbox
            await mark_keys_delivered(db, tenant_id, half)
            return Outcome(tenant_id, month, "unsure", _may_have_gone(month, today))
        account = await lock.fetchval("select name from tenant")
        first, end = month_bounds(int(month[:4]), int(month[5:]))
        stores = await month_stores(lock, first, end)
        # one store keeps the account's own key; with several each has a deck of its own, so their sales are never added together
        wanted = [(key, {}, None)] if len(stores) < 2 else [("%s:%s" % (key, s["id"]), {"connection_id": str(s["id"])}, s["label"]) for s in stores]
        decks, keys, left_out = [], [], []
        first_failure: ReportError | None = None
        complete: list[str] = []  # worth saying, though nothing is missing for it
        for s in [s for s in stores if not s["active"]]:
            last = await _read_to(lock, s["id"], end, today)
            if last is not None:
                left_out.append("%s is disconnected. Its sales are here to %d %s, so the %s figures are missing days." % (s["label"], last.day, last.strftime("%B"), month_name(month)))
            elif len(stores) > 1:
                complete.append("%s is disconnected. Its deck holds the sales saved for %s." % (s["label"], month_name(month)))
                left_out.append(complete[-1])
        for run_key, named, label in wanted:
            try:
                state, run = await claim(db, tenant_id, run_key, month)
                if state != "done" or not run.delivered:
                    run = await build(db, tenant_id, run_key, month, as_of=today, **named)
            except ReportError as exc:
                first_failure = first_failure or exc
                left_out.append("No report for %s: %s." % (label, plain_reason(exc, month)))
                continue
            decks.append((label, run.deck))
            keys.append(run_key)
        if not decks:
            raise first_failure
        # an ad account that stopped syncing is said in the mail and on the Reports page, since only a person can reconnect it
        unread: list[tuple[str, list[date]]] = []
        for _, named, _ in wanted:
            try:
                inputs = await load_inputs(db, tenant_id, int(month[:4]), int(month[5:]), named.get("connection_id"))
            except ReportError:
                continue
            left_out.extend(line for line in inputs.stopped if line not in left_out)
            days = [d for d in inputs.unread if d >= first]
            if days:
                unread.append((inputs.label, days))
        left_out.extend(await behind(lock, month, today, left_out))
        # a day the deck left out because it was read only in part, where nothing above says the store is behind
        left_out.extend("%s: %s %s not read in full when this report was made, so %s left out."
                        % (label, span_words(days), "was" if len(days) == 1 else "were", "it is" if len(days) == 1 else "they are")
                        for label, days in unread if not any(label in line for line in left_out))
        message = report_mail(to=email, account=account, month=month, decks=decks, left_out=left_out)
        try:
            await _hand_to_mail(db, tenant_id, keys, send, message)
        except MaybeSent:
            # sending it again could put a second copy in the client's inbox, so a person decides
            await mark_keys_delivered(db, tenant_id, keys)
            return Outcome(tenant_id, month, "unsure", _may_have_gone(month, today))
        except Exception:
            # it did not leave, so the next run sends it
            await _sending(db, tenant_id, keys, False)
            raise
        await mark_keys_delivered(db, tenant_id, keys)
    # the Reports page takes "went out." for a report that was short of something
    went = "went out" if any(line not in complete for line in left_out) else "went out complete"
    detail = "The %s report %s. %s" % (month_name(month), went, " ".join(left_out)) if left_out else ""
    return Outcome(tenant_id, month, "sent", detail)
