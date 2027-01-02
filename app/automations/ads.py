"""The ad account's writer: ads ranked into a plan (app/orchestration/meta_ad_rank.py), and campaign changes (meta_ads_write.py), each made only when a person confirms.

A plan is built by a person, or once a day by the clock when they asked for that, and building one only reads. Applying it, creating a campaign, pausing or
resuming an object and moving a spend cap all answer with what WOULD be written unless the request says `confirm: true`. Every write is added to `ad_write`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app import holds, outside
from app.automations import tools
from app.automations.words import why
from app.orchestration.errors import OrchestrationError, OutcomeUnknown
from app.orchestration.meta_ad_rank import SCALE_ADSET, Action, AuditLog, AuditRow, Plan, Policy, apply_plan, build_plan, collect_days, read_state
from app.orchestration.meta_ads_write import NO_SPEND_CAP, MetaAdsWriter

log = logging.getLogger("hub")

#: A plan older than this is made again before it is applied: the figures it was judged on have moved.
PLAN_HOURS = 48
DEFAULT_DAYS = 14


class Refused(RuntimeError):
    """This cannot be done as asked. The message is for the person."""


class Stale(Refused):
    """Refused because the page that asked is behind what is held now: it reads again before anything else is pressed."""


def policy_from(raw: dict[str, Any]) -> Policy:
    try:
        return Policy(**raw)
    except TypeError:
        known = ", ".join(f.name for f in dataclasses.fields(Policy))
        raise Refused("A policy has min_spend, dead_spend and budget_ceiling, and may have: %s." % known) from None
    except ValueError as exc:
        raise Refused(str(exc)) from None


async def _writer(worker_db, tenant_id: str) -> tuple[MetaAdsWriter, str, tools.Connected]:
    """The writer of the account connected now, that account's id, and the connection: what is kept about a call is kept under its account."""
    found = await tools.need(worker_db, tenant_id, "meta_ads")
    return found.client(), found.values["ad_account_id"], found


#: A plan or a write of the ad account connected now. With none connected, everything held is shown.
#: how a plan's note about a raise left out begins; the page shows these notes
RAISED = "Raised already"
_OWN = "(account is null or account = coalesce((select account from tool_connection where tool = 'meta_ads'), account))"


def _plan_row(row) -> dict[str, Any]:
    return {"id": str(row["id"]), "since": row["since"].isoformat(), "until": row["day"].isoformat(), "currency": row["currency"], "policy": json.loads(row["policy"]),
            "stats": json.loads(row["stats"]), "actions": json.loads(row["actions"]), "notes": json.loads(row["notes"]), "campaigns": json.loads(row["campaigns"]),
            "names": json.loads(row["names"]), "trigger": row["trigger"], "created_at": row["created_at"].isoformat(), "applied_at": row["applied_at"] and row["applied_at"].isoformat()}


async def make_plan(app_db, worker_db, tenant_id: str, policy: Policy, days: int, trigger: str) -> dict[str, Any]:
    """Read the last `days` complete days and keep the plan they give. Nothing is written to the ad account."""
    writer, account, connected = await _writer(worker_db, tenant_id)
    until = datetime.now(timezone.utc).date() - timedelta(days=1)
    since = until - timedelta(days=max(days, policy.dead_days) - 1)

    def work():
        rows = collect_days(writer, account, since, until)
        budgets, status = read_state(writer, rows)
        campaigns = [{k: c.get(k) for k in ("id", "name", "status", "effective_status", "spend_cap")} for c in writer.iter_campaigns(account)]
        for campaign in campaigns:
            if str(campaign.get("spend_cap")) == str(NO_SPEND_CAP):
                campaign["spend_cap"] = None  # what a removed cap reads back as, not an amount
        names = {"ads": {r.ad_id: r.ad_name for r in rows if r.ad_name}, "adsets": {r.adset_id: r.adset_name for r in rows if r.adset_name}}
        return build_plan(rows, policy, until, adset_budgets=budgets, ad_status=status), campaigns, names

    try:
        plan, campaigns, names = await outside.run("meta_ads", work)
    finally:
        writer.close()
    stats = [{**dataclasses.asdict(s), "first_day": s.first_day.isoformat(), "roas_bp": s.roas_bp} for s in plan.stats]
    landed = await _drop_raised(app_db, tenant_id, plan, names)
    async with app_db.tenant(tenant_id) as conn:
        if not await tools.still_connected(conn, connected):
            raise Refused("The ad account was changed while it was being read. Make the plan again.")
        row = await conn.fetchrow(
            "insert into ad_plan (tenant_id, since, day, currency, policy, stats, actions, notes, campaigns, trigger, names, account) "
            "values ($1::uuid, $2, $3, $4, $5::jsonb, $6::jsonb, $7::jsonb, $8::jsonb, $9::jsonb, $10, $11::jsonb, $12) returning *",
            tenant_id, since, until, plan.currency, json.dumps(dataclasses.asdict(policy)), json.dumps(stats),
            json.dumps([dataclasses.asdict(a) for a in plan.actions]), json.dumps(plan.notes), json.dumps(campaigns), trigger, json.dumps(names), connected.account)
    # a plan was just made, by the clock or by hand: a daily one that failed earlier is no longer what there is to say
    await tools.set_problem(worker_db, connected, None)
    # a raise whose answer was lost and which the read just now shows in place is settled in the log, under the plan that found it
    for before in landed:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        await _record(app_db, tenant_id, str(row["id"]), AuditRow(before["key"], SCALE_ADSET, before["object_id"], before["before"], before["after"], "ALREADY", "read back from Meta", now), trigger, connected.account)
    return _plan_row(row)


async def _drop_raised(app_db, tenant_id: str, plan: Plan, names: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    """One raise per ad set for one day's figures. A second plan of the day leaves out a raise that was made, or that had no answer and is now read in
    place, so it is not stacked on top of itself. Returns the latter, to be written down as made."""
    keys = [a.key for a in plan.actions if a.kind == SCALE_ADSET]
    if not keys:
        return []
    async with app_db.tenant(tenant_id) as conn:
        last = {r["key"]: r for r in await conn.fetch("select distinct on (key) key, object_id, before, after, outcome from ad_write where key = any($1::text[]) "
                                                   "and outcome in ('APPLIED', 'ALREADY', 'UNKNOWN', 'SENDING') and " + _OWN + " order by key, id desc", keys)}
    landed, kept = [], []
    for action in plan.actions:
        earlier = last.get(action.key)
        unknown = earlier is not None and earlier["outcome"] in ("UNKNOWN", "SENDING") and action.before == earlier["after"]
        if earlier is None or not (unknown or earlier["outcome"] in ("APPLIED", "ALREADY")):
            kept.append(action)
            continue
        plan.notes.append("%s: ad set %s was raised already for these days, so it is not raised again." % (RAISED, names["adsets"].get(action.object_id, action.object_id)))
        if unknown:
            landed.append(dict(earlier))
    plan.actions[:] = kept
    return landed


def _meta(detail: str) -> str:
    """Meta's words as recorded, without the status code this server puts in front of them."""
    # a send that got no answer, or never left, is recorded with the request line or the fault's class name: neither is Meta's words
    if re.search(r"got no answer|answered \d+; it may have been applied", detail):
        return "Meta did not answer."
    if "transport failure" in detail:
        return "Meta could not be reached."
    words = re.sub(r"^HTTP \d+: ", "", detail).rstrip()
    # the sentence after it must not read on from Meta's words
    if words and words[-1] not in ".!?":
        words += "."
    return words + " Replace the access token under Connected tools." if re.search(r"access token", words, re.I) else words


def _campaigns(plan: dict[str, Any] | None, changes) -> list[dict[str, Any]]:
    """The campaigns as they are now: what the plan read, with what this hub has changed since."""
    held = {c["id"]: dict(c) for c in (plan or {}).get("campaigns", [])}
    for w in changes:
        kind, object_id, after = w["kind"], w["object_id"], w["after"]
        if w["outcome"] == "UNKNOWN":
            if object_id in held and kind == "SET_STATUS":
                held[object_id]["status"] = held[object_id]["effective_status"] = "UNKNOWN"
            elif object_id in held:
                held[object_id]["cap_unknown"] = True
            continue
        if kind == "CREATE_CAMPAIGN":
            cap = after.rsplit(" ", 1)[-1]
            held.setdefault(object_id, {"id": object_id, "name": w["detail"], "status": "PAUSED", "effective_status": "PAUSED", "spend_cap": cap})
        elif object_id in held:
            if kind == "SET_STATUS":
                held[object_id]["status"] = held[object_id]["effective_status"] = after
            else:
                held[object_id]["spend_cap"] = None if kind == "REMOVE_SPEND_CAP" else after
                held[object_id].pop("cap_unknown", None)
    return list(held.values())


async def _currency(app_db, worker_db, tenant_id: str) -> str | None:
    """The money the ad account is kept in, asked once, so a form can take amounts in it before there is a plan."""
    found = await tools.load(worker_db, tenant_id, "meta_ads")
    if found is None:
        return None
    if found.settings.get("currency"):
        return found.settings["currency"]
    writer = found.client()
    try:
        read = await outside.run("meta_ads", writer.read_object, "act_%s" % found.values["ad_account_id"], "currency")
    except Exception:  # noqa: BLE001  the page is still shown; the next look asks again
        log.warning("ad account currency not read", extra={"event": "ad_currency_not_read"})
        return None
    finally:
        writer.close()
    currency = str(read.get("currency") or "")[:3] or None
    if currency:
        await tools.set_setting(app_db, tenant_id, "meta_ads", "currency", currency, of=found)
    return currency


async def overview(app_db, tenant_id: str, worker_db=None) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select * from ad_plan where " + _OWN + " order by created_at desc limit 1")
        writes = await conn.fetch("select kind, object_id, before, after, case when outcome = 'SENDING' then 'UNKNOWN' else outcome end as outcome, detail, at from ad_write w "
                                  "where not (outcome = 'SENDING' and exists (select 1 from ad_write l where l.key = w.key and l.plan_id is not distinct from w.plan_id and l.id > w.id)) "
                                  "and " + _OWN + " order by id desc limit 50")
        changes = await conn.fetch("select kind, object_id, after, detail, outcome from ad_write where (outcome in ('APPLIED', 'ALREADY') or (outcome = 'UNKNOWN' and kind <> 'CREATE_CAMPAIGN')) "
                                   "and kind in ('CREATE_CAMPAIGN', 'SET_STATUS', 'SPEND_CAP', 'REMOVE_SPEND_CAP') and ($1::timestamptz is null or at > $1) and " + _OWN + " order by id",
                                   None if row is None else row["created_at"])
        daily = await conn.fetchval("select coalesce((settings ->> 'daily')::boolean, false) from tool_connection where tool = 'meta_ads'")
    plan = None if row is None else _plan_row(row)
    out: dict[str, Any] = {"plan": plan, "writes": [{**dict(w), "detail": _meta(w["detail"]), "at": w["at"].isoformat()} for w in writes], "daily": bool(daily)}
    campaigns = _campaigns(plan, changes)
    currency = (plan or {}).get("currency") or (await _currency(app_db, worker_db, tenant_id) if worker_db is not None else None)
    if campaigns:
        out["campaigns"] = campaigns
    if currency:
        out["currency"] = currency
    return out


async def set_daily(app_db, tenant_id: str, policy: Policy, days: int, daily: bool) -> None:
    await tools.set_setting(app_db, tenant_id, "meta_ads", "policy", dataclasses.asdict(policy))
    await tools.set_setting(app_db, tenant_id, "meta_ads", "days", days)
    await tools.set_setting(app_db, tenant_id, "meta_ads", "daily", daily)


async def daily_plan(app_db, worker_db, tenant_id: str) -> None:
    """The clock's turn for one tenant: a new plan from the saved policy, for a person to read. It never applies one."""
    found = await tools.load(worker_db, tenant_id, "meta_ads")
    if found is None or not found.settings.get("daily") or not found.settings.get("policy"):
        return
    try:
        await make_plan(app_db, worker_db, tenant_id, policy_from(found.settings["policy"]), int(found.settings.get("days", DEFAULT_DAYS)), "clock")
    except Exception as exc:  # noqa: BLE001  said on the connection, tried again tomorrow
        log.warning("daily ad plan failed", extra={"event": "ad_plan_failed"})
        await tools.set_problem(worker_db, found, "The daily plan failed: %s It is tried again tomorrow." % why("Meta", exc))


async def _record(app_db, tenant_id: str, plan_id: str | None, row: AuditRow, actor: str, account: str | None) -> None:
    """`account` is the one the call was made on, which is not the one connected now when another was connected while it ran."""
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute(
            "insert into ad_write (tenant_id, plan_id, key, kind, object_id, before, after, outcome, detail, actor, account) "
            "values ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
            tenant_id, plan_id, row.key, row.kind, row.object_id, row.before, row.after, row.outcome, row.detail[:400], actor, account)


class _StoredAudit(AuditLog):
    """The audit log of one apply: what was settled before comes from the database, and each new row is written there before the next call is made."""

    def __init__(self, earlier: list[AuditRow], write):
        super().__init__()
        self.rows, self._write = earlier, write

    def add(self, row: AuditRow) -> None:
        super().add(row)
        self._write(row)


def _problems(rows: list[AuditRow], names: dict[str, dict[str, str]], unsure: set[str] = frozenset()) -> list[str]:
    """A sentence for each change of a plan that did not happen, with why."""
    out = []
    for r in rows:
        pause = r.kind == "PAUSE_AD"
        name = names.get("ads" if pause else "adsets", {}).get(r.object_id, r.object_id)
        what = "Pausing ad %s" % name if pause else "Changing the daily budget of ad set %s" % name
        if r.outcome in ("FAILED", "DEFERRED") and r.key in unsure:
            out.append("%s may already have happened on an earlier try, and Meta did not answer this time. Make a new plan to see." % what)
        elif r.outcome == "FAILED":
            said = _meta(r.detail)
            out.append("%s did not happen. %s" % (what, said if said.startswith("Meta ") else "Meta said: " + said))
        elif r.outcome == "UNKNOWN":
            out.append("%s may or may not have happened. Make a new plan to see." % what)
        elif r.outcome == "DRIFTED":
            out.append("%s was not done: it has changed since the plan was made. Make a new plan." % what)
    return out


async def apply(app_db, worker_db, tenant_id: str, plan_id: str, actor: str, confirm: bool) -> dict[str, Any]:
    async with app_db.tenant(tenant_id) as conn:
        row = await conn.fetchrow("select *, created_at < now() - make_interval(hours => $2) as stale, "
                                  "exists (select 1 from ad_plan n where n.created_at > p.created_at) as superseded, not " + _OWN + " as moved from ad_plan p where id = $1::uuid", plan_id, PLAN_HOURS)
    if row is None:
        raise LookupError("no such plan")
    actions = [Action(**a) for a in json.loads(row["actions"])]
    if not confirm:
        return {"dry_run": True, "would_write": [dataclasses.asdict(a) for a in actions]}
    if row["stale"] or row["superseded"] or row["moved"]:
        raise Stale("That plan is out of date. Make a new one and read it before applying.")
    async with app_db.tenant(tenant_id) as conn:
        if not await conn.fetchval("update ad_plan set lease_until = now() + $2::text::interval where id = $1::uuid and (lease_until is null or lease_until < now()) returning 1",
                                   plan_id, holds.INTERVAL):
            raise Stale("That plan is being applied now.")
        # this plan's own writes, and the raises any plan of this account made for the same days
        found = await conn.fetch(
            "select key, kind, object_id, before, after, outcome, detail, at, plan_id::text as plan_id, at < now() - interval '5 minutes' as old from ad_write "
            "where key = any($1::text[]) and (plan_id = $2::uuid or kind = 'SCALE_ADSET') and " + _OWN + " order by id", [a.key for a in actions], plan_id)
    earlier = [AuditRow(**{k: v for k, v in {**dict(r), "at": r["at"].isoformat()}.items() if k not in ("plan_id", "old")}) for r in found]
    # a send with nothing recorded after it was never answered; one that was refused has the refusal after it
    last = {r["key"]: r for r in found}
    unanswered = {key for key, r in last.items() if r["outcome"] == "SENDING"}
    unsure = unanswered | {r.key for r in earlier if r.outcome == "UNKNOWN"}
    done = False

    async def renew() -> None:
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update ad_plan set lease_until = now() + $2::text::interval where id = $1::uuid", plan_id, holds.INTERVAL)

    beat = holds.keep(renew)
    try:
        for key in unanswered:
            r = last[key]
            # written down now, so that whatever this apply records next does not read as Meta's answer to it
            if r["plan_id"] == plan_id or r["old"]:
                lost = AuditRow(key, r["kind"], r["object_id"], r["before"], r["after"], "UNKNOWN", "the server stopped before Meta's answer was recorded", r["at"].isoformat())
                await _record(app_db, tenant_id, r["plan_id"], lost, actor, row["account"])
                earlier.append(lost)
        writer, _, connected = await _writer(worker_db, tenant_id)
        loop = asyncio.get_running_loop()
        record = lambda r: asyncio.run_coroutine_threadsafe(_record(app_db, tenant_id, plan_id, r, actor, connected.account), loop).result(timeout=30)  # noqa: E731
        try:
            result = await outside.run("meta_ads", apply_plan, writer, Plan(row["day"], row["currency"], [], actions), _StoredAudit(earlier, record), about_to_raise=record)
        finally:
            writer.close()
        # a plan with a change that did not happen is not applied: it can be applied again once the reason is gone
        done = result.stopped_by is None and not any(r.outcome in ("FAILED", "UNKNOWN") for r in result.rows) and (not result.rows or any(r.outcome in ("APPLIED", "ALREADY") for r in result.rows))
    finally:
        await holds.drop(beat)
        async with app_db.tenant(tenant_id) as conn:
            await conn.execute("update ad_plan set lease_until = null, applied_at = case when $2 then now() else applied_at end where id = $1::uuid", plan_id, done)
    return {"dry_run": False, "writes": [dataclasses.asdict(r) for r in result.rows], "skipped": result.skipped, "stopped_by": result.stopped_by,
            "applied": sum(r.outcome == "APPLIED" for r in result.rows), "problems": _problems(result.rows, json.loads(row["names"]), unsure),
            # changes that may have happened, so that a count of the answered ones is not said as the whole of it
            "unknown": sum(r.outcome == "UNKNOWN" or (r.outcome in ("FAILED", "DEFERRED") and r.key in unsure) for r in result.rows)}


def _in_place(landed, writer) -> bool:
    try:
        return bool(landed(writer))
    except Exception:  # noqa: BLE001  Meta still does not answer, so it stays unknown
        return False


async def _one_write(app_db, worker_db, tenant_id: str, actor: str, kind: str, object_id: str, before: str, after: str, work, landed=None) -> Any:
    """One change outside a plan, recorded whether it went through or not. `landed` reads back a change whose answer was lost."""
    writer, account, connected = await _writer(worker_db, tenant_id)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    key = "%s:%s:%s" % (at, kind, object_id)
    try:
        try:
            value = await outside.run("meta_ads", work, writer, account)
        except OutcomeUnknown:
            if landed is None or not await outside.run("meta_ads", _in_place, landed, writer):
                raise
            value = None
    except OrchestrationError as exc:
        outcome = "UNKNOWN" if isinstance(exc, OutcomeUnknown) else "FAILED"
        await _record(app_db, tenant_id, None, AuditRow(key, kind, object_id, before, after, outcome, str(exc), at), actor, connected.account)
        raise
    finally:
        writer.close()
    return value, key, at, connected.account


async def create_campaign(app_db, worker_db, tenant_id: str, actor: str, name: str, objective: str, spend_cap: int, confirm: bool) -> dict[str, Any]:
    """A campaign by this name, created paused with its spend cap, or the one already there."""
    if not confirm:
        return {"dry_run": True, "would_write": {"create_campaign": name, "objective": objective, "spend_cap": spend_cap, "status": "PAUSED"}}
    # two asks at once would both find no campaign of the name and both make one
    async with holds.named_turn(app_db, tenant_id, "campaign:" + name):
        (campaign_id, created), key, at, account = await _one_write(app_db, worker_db, tenant_id, actor, "CREATE_CAMPAIGN", name, "", "PAUSED cap %d" % spend_cap,
                                                           lambda w, account: w.ensure_campaign(account, name, objective, spend_cap=spend_cap))
        await _record(app_db, tenant_id, None, AuditRow(key, "CREATE_CAMPAIGN", campaign_id, "", "PAUSED cap %d" % spend_cap, "APPLIED" if created else "ALREADY", name, at), actor, account)
    return {"dry_run": False, "campaign_id": campaign_id, "created": created}


async def change(app_db, worker_db, tenant_id: str, actor: str, object_id: str, field: str, value: str, confirm: bool) -> dict[str, Any]:
    """`field` is status (PAUSED or ACTIVE), spend_cap (minor units) or remove_spend_cap. What the object holds now is read first and shown."""
    writer, _, _ = await _writer(worker_db, tenant_id)
    read_field = "status" if field == "status" else "spend_cap"
    try:
        before = str((await outside.run("meta_ads", writer.read_object, object_id, read_field)).get(read_field, ""))
    finally:
        writer.close()
    kind = {"status": "SET_STATUS", "spend_cap": "SPEND_CAP", "remove_spend_cap": "REMOVE_SPEND_CAP"}[field]
    after = "none" if field == "remove_spend_cap" else value
    if not confirm:
        return {"dry_run": True, "would_write": {"object_id": object_id, "field": read_field, "before": before, "after": after}}

    def work(w, _account):
        if field == "status":
            w.set_status(object_id, value)
        elif field == "spend_cap":
            w.set_spend_cap(object_id, int(value))
        else:
            w.remove_spend_cap(object_id)

    def landed(w) -> bool:
        return str(w.read_object(object_id, read_field).get(read_field, "")) == (str(NO_SPEND_CAP) if field == "remove_spend_cap" else value)

    _, key, at, account = await _one_write(app_db, worker_db, tenant_id, actor, kind, object_id, before, after, work, landed)
    await _record(app_db, tenant_id, None, AuditRow(key, kind, object_id, before, after, "APPLIED", "", at), actor, account)
    return {"dry_run": False, "object_id": object_id, "before": before, "after": after}
