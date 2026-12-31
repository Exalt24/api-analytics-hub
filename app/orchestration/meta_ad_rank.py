"""Rank a Meta ad account's ads by return on ad spend, label each winner, learning, hold or dead, and turn the labels into the writes `meta_ads_write.py` already knows: pause a dead ad and raise a
winner's ad set budget one bounded step. The plan is built first and can be read as a dry run; `apply_plan` carries it out, and carrying it out twice does nothing the second time.

The listing this was built for names "ad performance rankings", "winner scaling" and "dead-ad management". The rules below are this module's own policy, not Meta's; each number is a field of `Policy`
so a caller states it. Written from the Insights pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10): `level=ad` with `time_increment=1` returns one row per ad per day, `spend` and
`impressions` are numeric strings, and purchases are the `omni_purchase` entry of `actions` and `action_values` (`app/connectors/meta.py` reads the same entry and refuses to add the other purchase action
types, because the pages do not say how they overlap).

MONEY is integer minor units from the first step: `spend` and the purchase value are converted with `meta._minor_units` (a float is refused, an amount finer than a minor unit is rounded half up), a
budget step is the exact `scaled_budget` of meta_ads_write.py, and ROAS is never a float: it is compared as `value * 100 >= roas_pct * spend`, and shown as basis points by integer division.

WHAT A LABEL MEANS:
  * LEARNING: not enough evidence to call it either way (spend under `min_spend`, fewer than `min_purchases` purchases, fewer than `min_impressions` impressions, or the account did not report
    purchases). An ad younger than `dead_days` is never DEAD, so it is LEARNING until it has the sample. A LEARNING ad is never ranked and never a winner, however high its ROAS, because a handful of lucky sales on a small spend is how a loser gets scaled.
  * WINNER: enough evidence and ROAS at or above `winner_roas_pct` percent (200 means 2.00x).
  * HOLD: enough evidence and ROAS below that bar. Left alone.
  * DEAD: spent at least `dead_spend` in the last `dead_days` days and had no purchase in those days, and has existed that long. A day whose row carries no `actions` list is not read as zero purchases
    unless `unreported_is_zero` is set, because the pages do not say whether Meta leaves the list out for none or for not reporting.
UNSTATED by the saved pages: whether `actions` is left out of a row with no purchase (hence the flag), and any batch read of several objects (so statuses and budgets are read one object at a time).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.connectors.base import UpstreamBroken
from app.connectors.meta import ATTRIBUTION_WINDOW, MetaConnector, _minor_units, _whole_number

from .errors import ApiError, OrchestrationError, OutcomeUnknown, RateLimitedError
from .meta_ads_write import GuardRefused, MetaAdsWriter, scaled_budget

WINNER, LEARNING, HOLD, DEAD = "WINNER", "LEARNING", "HOLD", "DEAD"
PAUSE_AD, SCALE_ADSET = "PAUSE_AD", "SCALE_ADSET"


@dataclass(frozen=True)
class AdDay:
    ad_id: str
    adset_id: str
    campaign_id: str
    day: date
    spend: int  #: minor units
    impressions: int
    purchases: int | None  #: None when the row carries no `actions` list
    value: int | None  #: minor units, None when the row carries no `action_values` list
    currency: str
    ad_name: str | None = None
    adset_name: str | None = None


def parse_insight_row(row: Mapping[str, Any]) -> AdDay:
    """One `level=ad`, `time_increment=1` row to an AdDay. Money is read as exact minor units; a malformed field is refused, never guessed."""
    for key in ("ad_id", "adset_id", "date_start", "spend", "account_currency"):
        if not row.get(key):
            raise UpstreamBroken("an insights row has no %s" % key)
    currency = str(row["account_currency"])
    what = "ad %s on %s" % (row["ad_id"], row["date_start"])
    count = MetaConnector._purchase(row.get("actions"), "actions on " + what)
    amount = MetaConnector._purchase(row.get("action_values"), "action_values on " + what)
    return AdDay(
        ad_id=str(row["ad_id"]), adset_id=str(row["adset_id"]), campaign_id=str(row.get("campaign_id") or ""), day=date.fromisoformat(str(row["date_start"])),
        spend=_minor_units(row["spend"], currency, "spend on " + what), impressions=_whole_number(row.get("impressions", "0"), "impressions on " + what),
        purchases=None if count is None else _whole_number(count, "purchases on " + what), value=None if amount is None else _minor_units(amount, currency, "purchase value on " + what),
        currency=currency, ad_name=str(row["ad_name"])[:200] if row.get("ad_name") else None, adset_name=str(row["adset_name"])[:200] if row.get("adset_name") else None)


@dataclass(frozen=True)
class Policy:
    min_spend: int  #: minor units; under this an ad is LEARNING
    dead_spend: int  #: minor units spent in the last `dead_days` days with no purchase
    budget_ceiling: int  #: minor units; no ad set daily budget is raised above it
    min_purchases: int = 5
    min_impressions: int = 1000
    winner_roas_pct: int = 200
    dead_days: int = 3
    step_pct: int = 20  #: one budget step, in whole percent; `scaled_budget` refuses more than its own guard allows
    unreported_is_zero: bool = False

    def __post_init__(self) -> None:
        for name in ("min_spend", "dead_spend", "budget_ceiling", "min_purchases", "min_impressions", "winner_roas_pct", "dead_days", "step_pct"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValueError("%s must be a whole number of at least 0" % name)
        if self.dead_days < 1 or self.min_spend < 1 or self.dead_spend < 1 or self.winner_roas_pct < 1:
            raise ValueError("dead_days, min_spend, dead_spend and winner_roas_pct must be at least 1")


@dataclass(frozen=True)
class AdStats:
    ad_id: str
    adset_id: str
    spend: int
    purchases: int
    value: int
    impressions: int
    label: str
    reason: str
    rank: int | None  #: 1 is the best; None for an ad with too little evidence to rank
    tail_spend: int
    first_day: date

    @property
    def roas_bp(self) -> int | None:
        """Return on ad spend in basis points (20000 is 2.00x), by integer division; None when nothing was spent."""
        return self.value * 10000 // self.spend if self.spend else None


def evaluate(days: Iterable[AdDay], policy: Policy, until: date) -> list[AdStats]:
    """Label and rank every ad that has a row. `until` is the last day of the window; the dead test looks at the `dead_days` days that end on it."""
    by_ad: dict[str, list[AdDay]] = {}
    currencies: set[str] = set()
    for d in days:
        by_ad.setdefault(d.ad_id, []).append(d)
        currencies.add(d.currency)
    if len(currencies) > 1:
        raise ValueError("one account reports one currency, got %s" % ", ".join(sorted(currencies)))
    tail_from = until - timedelta(days=policy.dead_days - 1)
    rows: list[tuple[AdStats, Fraction | None]] = []
    for ad_id, ds in by_ad.items():
        ds.sort(key=lambda d: d.day)
        if len({d.day for d in ds}) != len(ds):
            raise ValueError("ad %s has two rows for one day" % ad_id)
        spend = sum(d.spend for d in ds)
        impressions = sum(d.impressions for d in ds)
        unreported = any(d.purchases is None and d.spend > 0 for d in ds) and not policy.unreported_is_zero
        purchases = sum(d.purchases or 0 for d in ds)
        value = sum(d.value or 0 for d in ds)
        tail = [d for d in ds if d.day >= tail_from]
        tail_spend = sum(d.spend for d in tail)
        tail_unreported = any(d.purchases is None and d.spend > 0 for d in tail) and not policy.unreported_is_zero
        tail_purchases = sum(d.purchases or 0 for d in tail)
        first = ds[0].day
        old_enough = first <= tail_from
        if tail_spend >= policy.dead_spend and tail_purchases == 0 and not tail_unreported and old_enough:
            label, reason = DEAD, "spent %d in the last %d days with no purchase" % (tail_spend, policy.dead_days)
        elif spend < policy.min_spend:
            label, reason = LEARNING, "spend %d is under the minimum %d" % (spend, policy.min_spend)
        elif unreported:
            label, reason = LEARNING, "purchase counts are not reported on every spend day"
        elif purchases < policy.min_purchases:
            label, reason = LEARNING, "%d purchases is under the minimum sample of %d" % (purchases, policy.min_purchases)
        elif impressions < policy.min_impressions:
            label, reason = LEARNING, "%d impressions is under the minimum %d" % (impressions, policy.min_impressions)
        elif value * 100 >= policy.winner_roas_pct * spend:
            label, reason = WINNER, "ROAS %d bp over %d spend and %d purchases" % (value * 10000 // spend, spend, purchases)
        else:
            label, reason = HOLD, "ROAS %d bp is under the winner bar of %d percent" % (value * 10000 // spend, policy.winner_roas_pct)
        qualified = spend >= policy.min_spend and purchases >= policy.min_purchases and impressions >= policy.min_impressions and not unreported
        rows.append((AdStats(ad_id, ds[-1].adset_id, spend, purchases, value, impressions, label, reason, None, tail_spend, first), Fraction(value, spend) if qualified and spend else None))
    ranked = sorted((r for r in rows if r[1] is not None), key=lambda r: (-r[1], -r[0].spend, r[0].ad_id))
    rank_of = {r[0].ad_id: i + 1 for i, r in enumerate(ranked)}
    out = [AdStats(s.ad_id, s.adset_id, s.spend, s.purchases, s.value, s.impressions, s.label, s.reason, rank_of.get(s.ad_id), s.tail_spend, s.first_day) for s, _ in rows]
    out.sort(key=lambda s: (s.rank is None, s.rank or 0, s.ad_id))
    return out


# --------------------------------------------------------------------------------------------- the plan
@dataclass(frozen=True)
class Action:
    key: str  #: `{day}:{kind}:{object id}`: one write per object per day
    kind: str
    object_id: str
    before: str  #: PAUSE_AD: the status read; SCALE_ADSET: the daily budget read, minor units
    after: str
    reason: str
    step_pct: int = 0
    ceiling: int = 0


@dataclass
class Plan:
    day: date
    currency: str
    stats: list[AdStats]
    actions: list[Action] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def render(self) -> str:
        """The dry run as text: one line per ad, then one per action."""
        lines = ["plan for %s (%s)" % (self.day.isoformat(), self.currency)]
        for s in self.stats:
            lines.append("  %-8s ad %s rank %s spend %d purchases %d: %s" % (s.label, s.ad_id, s.rank if s.rank else "-", s.spend, s.purchases, s.reason))
        lines += ["  ACTION %s %s %s -> %s (%s)" % (a.kind, a.object_id, a.before, a.after, a.reason) for a in self.actions]
        lines += ["  NOTE %s" % n for n in self.notes]
        return "\n".join(lines)


def build_plan(days: Iterable[AdDay], policy: Policy, until: date, *, adset_budgets: Mapping[str, int], ad_status: Mapping[str, str]) -> Plan:
    """A dry-run plan: pause each DEAD ad that is still ACTIVE, and raise the daily budget of each ad set that holds a WINNER by one bounded step. Nothing is sent."""
    days = list(days)
    stats = evaluate(days, policy, until)
    plan = Plan(until, days[0].currency if days else "", stats)
    for s in sorted((s for s in stats if s.label == DEAD), key=lambda s: s.ad_id):
        status = ad_status.get(s.ad_id)
        if status is None:
            plan.notes.append("ad %s is dead but its status was not read; no pause planned" % s.ad_id)
        elif status != "ACTIVE":
            plan.notes.append("ad %s is dead and already %s" % (s.ad_id, status))
        else:
            plan.actions.append(Action("%s:%s:%s" % (until, PAUSE_AD, s.ad_id), PAUSE_AD, s.ad_id, status, "PAUSED", s.reason))
    winners: dict[str, list[AdStats]] = {}
    for s in stats:
        if s.label == WINNER:
            winners.setdefault(s.adset_id, []).append(s)
    for adset_id in sorted(winners):
        current = adset_budgets.get(adset_id)
        if current is None:
            plan.notes.append("ad set %s holds a winner but its daily budget was not read (it may use a campaign budget); no step planned" % adset_id)
            continue
        try:
            new = scaled_budget(current, Fraction(policy.step_pct, 100), ceiling=policy.budget_ceiling)
        except GuardRefused as err:
            plan.notes.append("ad set %s: %s" % (adset_id, err))
            continue
        if new == current:
            plan.notes.append("ad set %s is at its ceiling of %d" % (adset_id, policy.budget_ceiling))
            continue
        top = min(winners[adset_id], key=lambda s: s.rank or 10 ** 9)
        plan.actions.append(Action("%s:%s:%s" % (until, SCALE_ADSET, adset_id), SCALE_ADSET, adset_id, str(current), str(new), "winner ad %s: %s" % (top.ad_id, top.reason),
                                   policy.step_pct, policy.budget_ceiling))
    return plan


# --------------------------------------------------------------------------------------------- the audit log and the apply step
@dataclass
class AuditRow:
    key: str
    kind: str
    object_id: str
    before: str
    after: str
    outcome: str  #: APPLIED, ALREADY, DRIFTED, UNKNOWN, FAILED, DEFERRED
    detail: str
    at: str


class AuditLog:
    """One row per write attempt, in memory or appended to a JSON lines file. `settled(key)` is true for a key that was applied or found already in place."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self.rows: list[AuditRow] = []
        if self._path and self._path.exists():
            self.rows = [AuditRow(**json.loads(line)) for line in self._path.read_text("utf-8").splitlines() if line.strip()]

    def add(self, row: AuditRow) -> None:
        self.rows.append(row)
        if self._path:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row.__dict__, sort_keys=True) + "\n")

    def latest(self, key: str) -> AuditRow | None:
        found = [r for r in self.rows if r.key == key]
        return found[-1] if found else None

    def settled(self, key: str) -> bool:
        last = self.latest(key)
        return last is not None and last.outcome in ("APPLIED", "ALREADY")


@dataclass
class ApplyResult:
    rows: list[AuditRow] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  #: keys already settled by an earlier apply
    stopped_by: str | None = None

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.rows if r.outcome == outcome)


def apply_plan(writer: MetaAdsWriter, plan: Plan, audit: AuditLog, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
               about_to_raise: Callable[[AuditRow], None] | None = None) -> ApplyResult:
    """Carry out a plan. Each action is read back first: a pause of an ad already paused and a budget already at its target are recorded ALREADY and not written, a budget that is neither the planned
    start nor the planned target has DRIFTED (someone changed it since the plan) and is left alone. A key settled by an earlier apply is skipped, so a second apply of one plan writes nothing."""
    result = ApplyResult()

    def record(a: Action, outcome: str, detail: str = "") -> AuditRow:
        row = AuditRow(a.key, a.kind, a.object_id, a.before, a.after, outcome, detail, now().isoformat(timespec="seconds"))
        audit.add(row)
        result.rows.append(row)
        return row

    for a in plan.actions:
        if audit.settled(a.key):
            result.skipped.append(a.key)
            continue
        try:
            if a.kind == PAUSE_AD:
                status = writer.read_object(a.object_id, "status").get("status")
                if status == "PAUSED":
                    record(a, "ALREADY", "the ad was already paused")
                    continue
                writer.pause(a.object_id)
                record(a, "APPLIED", "was %s" % status)
            elif a.kind == SCALE_ADSET:
                raw = writer.read_object(a.object_id, "daily_budget").get("daily_budget")
                current = int(raw) if isinstance(raw, (str, int)) and str(raw).isdigit() else None
                if current is None:
                    record(a, "FAILED", "the ad set reports no daily budget")
                elif current == int(a.after):
                    record(a, "ALREADY", "the budget is already %d" % current)
                elif current != int(a.before):
                    record(a, "DRIFTED", "the budget is %d, the plan was made at %s" % (current, a.before))
                else:
                    if about_to_raise is not None:
                        # a server stopped between the write and its answer leaves this behind, so the next plan does not raise on top of it
                        about_to_raise(AuditRow(a.key, a.kind, a.object_id, a.before, a.after, "SENDING", "sent to Meta, no answer recorded", now().isoformat(timespec="seconds")))
                    new = writer.scale_adset_budget(a.object_id, current, Fraction(a.step_pct, 100), ceiling=a.ceiling)  # type: ignore[arg-type]
                    if new != int(a.after):
                        record(a, "FAILED", "the step gave %d, the plan said %s" % (new, a.after))
                    else:
                        record(a, "APPLIED", "%d to %d" % (current, new))
            else:
                record(a, "FAILED", "unknown action kind %s" % a.kind)
        except RateLimitedError as err:
            record(a, "DEFERRED", str(err))
            result.stopped_by = str(err)
            break
        except OutcomeUnknown as err:
            record(a, "UNKNOWN", str(err))  # the next apply reads the object first and so settles it
        except (ApiError, OrchestrationError) as err:
            record(a, "FAILED", str(err))
    return result


# --------------------------------------------------------------------------------------------- reading the account
def collect_days(writer: MetaAdsWriter, account_id: str, since: date, until: date) -> list[AdDay]:
    return [parse_insight_row(r) for r in writer.iter_ad_insights(account_id, since.isoformat(), until.isoformat())]


def read_state(writer: MetaAdsWriter, days: Iterable[AdDay]) -> tuple[dict[str, int], dict[str, str]]:
    """(daily budget by ad set, status by ad) for the ads and ad sets the insight rows name, one object per request."""
    ad_ids = sorted({d.ad_id for d in days})
    adset_ids = sorted({d.adset_id for d in days})
    status = {a: str(writer.read_object(a, "status").get("status")) for a in ad_ids}
    budgets: dict[str, int] = {}
    for s in adset_ids:
        raw = writer.read_object(s, "daily_budget").get("daily_budget")
        if isinstance(raw, (str, int)) and str(raw).isdigit():
            budgets[s] = int(raw)
    return budgets, status
