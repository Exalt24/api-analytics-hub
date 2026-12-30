"""The monthly report by email, for the accounts that switched it on (migrations/036, the Reports page).

Run once a day. For each account whose day has come, it builds the deck of the month that has just ended (the same claim as POST /api/reports/monthly, so a deck is
built once), mails it and marks the run delivered. A month already delivered, by this job or by another scheduler, is not sent again. A send that fails is left unmarked
and tried again the next day; one account's failure does not stop the others.

MAIL IS PLAIN SMTP from the environment: SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM, and SMTP_SECURITY of starttls (the default), ssl, or none
(accepted for a server on this machine only, since it would send the password in the clear).
"""
from __future__ import annotations

import os
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, timedelta
from email.message import EmailMessage
from typing import Callable, Mapping

from app.db import Database
from app.report.monthly import ReportError
from app.report.runs import RunInProgress, build, claim, mark_delivered

PPTX = ("application", "vnd.openxmlformats-officedocument.presentationml.presentation")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


class MailNotSet(Exception):
    """The environment does not say how to send mail."""


@dataclass(frozen=True)
class Outcome:
    tenant_id: str
    month: str
    #: sent, already_sent, busy or failed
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

    def send(message: EmailMessage) -> None:
        del message["From"]
        message["From"] = sender
        context = ssl.create_default_context()
        client = smtplib.SMTP_SSL(host, port, timeout=30, context=context) if security == "ssl" else smtplib.SMTP(host, port, timeout=30)
        with client:
            if security == "starttls":
                client.starttls(context=context)
            if user:
                client.login(user, password)
            client.send_message(message)

    return send


def report_mail(*, to: str, account: str, month: str, deck: bytes) -> EmailMessage:
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = "%s: report for %s" % (account, month_name(month))
    message.set_content("The monthly report of %s for %s is attached as a slide deck.\n\n"
                        "It is sent because the monthly email is switched on for this account on its Reports page." % (account, month_name(month)))
    message.add_attachment(deck, maintype=PPTX[0], subtype=PPTX[1], filename="monthly_report_%s.pptx" % month)
    return message


async def send_due(db: Database, worker_db: Database, send: Callable[[EmailMessage], None], *, today: date) -> list[Outcome]:
    """Send last month's report to every account that is due today. `db` is the request role, `worker_db` the role that may read every account's schedule."""
    async with worker_db.unscoped() as conn:
        due = await conn.fetch("select tenant_id, email from report_schedule where enabled and day_of_month <= $1 order by tenant_id", today.day)
    month = month_before(today)
    done: list[Outcome] = []
    for row in due:
        tenant_id = str(row["tenant_id"])
        try:
            done.append(await _send_one(db, tenant_id, row["email"], month, send, today))
        except RunInProgress:
            done.append(Outcome(tenant_id, month, "busy"))
        except ReportError as exc:
            done.append(Outcome(tenant_id, month, "failed", str(exc)))
        except (OSError, smtplib.SMTPException) as exc:
            done.append(Outcome(tenant_id, month, "failed", "the mail server: %s" % type(exc).__name__))
        except Exception as exc:  # noqa: BLE001  whatever else went wrong is this account's failure, and the next one is still sent
            done.append(Outcome(tenant_id, month, "failed", type(exc).__name__))
    return done


async def _send_one(db: Database, tenant_id: str, email: str, month: str, send: Callable[[EmailMessage], None], today: date) -> Outcome:
    key = "schedule:%s:%s" % (tenant_id, month)
    async with db.tenant(tenant_id) as lock:
        # held until the run is marked, so two copies of the job cannot both get past the check below
        if not await lock.fetchval("select pg_try_advisory_xact_lock(hashtextextended($1, 0))", key):
            return Outcome(tenant_id, month, "busy")
        if await lock.fetchval("select exists (select 1 from report_run where month = $1 and delivered_at is not null)", month):
            return Outcome(tenant_id, month, "already_sent")
        account = await lock.fetchval("select name from tenant")
        state, run = await claim(db, tenant_id, key, month)
        if state != "done":
            run = await build(db, tenant_id, key, month, as_of=today)
        send(report_mail(to=email, account=account, month=month, deck=run.deck))
        await mark_delivered(db, tenant_id, month)
    return Outcome(tenant_id, month, "sent")
