"""Stripe disputes, cancellations and the dead letter state against real Postgres, through the signed webhook receiver.

What is proven here: a signed charge.dispute.created takes the disputed credit out of the wallet once and closed gives it back (won) or writes it off (lost), with the
books reconciled after every case; a tampered, stale or wrongly signed dispute writes nothing; a replayed event id, a second event object and ten concurrent copies
change the wallet once; a closed that beats its created, and a dispute that beats its payment, are held and applied when what they waited for lands; a fault between
the claim and the ledger lines rolls the claim back so Stripe's retry applies the dispute and it is not lost; a customer who already spent the credit is a shortfall
on the row and not a negative wallet; a malformed event is dead-lettered with a notice and can be requeued; every attempt leaves an append-only audit row; one tenant never
sees another's disputes or audit. The cancellation and refund halves are in test_billing_webhooks_db.py; the one here shows they leave an audit row too.

No test here talks to Stripe: events are built by `Events` from the shapes on the saved events page and signed with the same header scheme (docs/billing.md, what was and was not run).
"""
from __future__ import annotations

import asyncio
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from billing_fixtures import CURRENCY, SECRETS, counts, needs_db, new_tenants, reset_billing_schema, topup_via_provider, with_rig  # noqa: E402

pytestmark = needs_db

import asyncpg  # noqa: E402

from app.billing import ledger, reports, subscriptions, wallet, webhooks  # noqa: E402
from app.billing.fake_provider import Events  # noqa: E402

NOW = int(time.time())


class World:
    pass


@pytest.fixture()
def world():
    reset_billing_schema()
    w = World()
    w.a, w.b = new_tenants("tenant-a", "tenant-b")
    return w


async def deliver(rig, event, **kw):
    body, header = rig.events.signed(event)
    return await webhooks.receive(rig.db, rig.router, body, header, SECRETS, **kw)


async def dispute_row(rig, tenant, dispute_id="dp_fake000001"):
    async with rig.db.tenant(tenant) as conn:
        return await conn.fetchrow("select * from billing_dispute where provider_dispute_id = $1", dispute_id)


async def balances(rig, tenant):
    async with rig.db.tenant(tenant) as conn:
        return {r["kind"]: -int(r["balance_minor"]) for r in await conn.fetch("select kind, balance_minor from billing_account")}


async def audit(rig, tenant):
    async with rig.db.tenant(tenant) as conn:
        return [(r["provider_event_id"], r["status"], r["attempt"]) for r in await conn.fetch("select * from billing_webhook_audit order by id")]


async def reconciled(rig, tenant):
    async with rig.db.tenant(tenant) as conn:
        return await reports.assert_reconciled(conn, tenant)


async def paid(rig, tenant, amount, key):
    res, _ = await topup_via_provider(rig, tenant, amount, key)
    return res.provider_payment_id


# ---- the money ------------------------------------------------------------------------------------------------------------------------

def test_a_dispute_holds_the_credit_and_winning_it_gives_it_back_and_the_books_reconcile_each_time(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-won")
        opened = await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1500))
        mid, row_mid, rec_mid = await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a)
        closed = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1500, status="won"))
        return opened, mid, row_mid, rec_mid, closed, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a), await balances(rig, world.a)
    opened, mid, row_mid, rec_mid, closed, end, row_end, rec_end, bal = with_rig(go)
    assert opened.status == "processed" and mid["spendable"] == 500 and (row_mid["status"], row_mid["held_minor"], row_mid["outcome"]) == ("needs_response", 1500, None) and rec_mid.ok
    assert closed.status == "processed" and end["spendable"] == 2000 and (row_end["outcome"], row_end["status"]) == ("won", "won") and rec_end.ok and bal["disputes"] == 0


def test_a_lost_dispute_writes_the_held_credit_off_and_it_never_comes_back(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-lost")
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 2000))
        closed = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 2000, status="lost"))
        async with rig.db.tenant(world.a) as conn:
            kinds = [r["kind"] for r in await conn.fetch("select kind from billing_transaction order by occurred_at, kind")]
            notes = [r["kind"] for r in await conn.fetch("select kind from billing_notification order by id")]
        return closed, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a), await balances(rig, world.a), kinds, notes
    closed, c, row, rec, bal, kinds, notes = with_rig(go)
    assert closed.status == "processed" and c["spendable"] == 0 and row["outcome"] == "lost" and rec.ok
    assert bal["disputes"] == 0 and bal["provider_clearing"] == 0 and sorted(kinds) == ["dispute_hold", "dispute_lost", "topup"] and notes == ["dispute_opened", "dispute_lost"]


def test_a_customer_who_already_spent_the_credit_is_a_shortfall_on_the_row_and_the_wallet_never_goes_negative(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-spent")
        async with rig.db.tenant(world.a) as conn:
            await conn.execute("insert into billing_usage_price (tenant_id, event_type, currency, unit_price_minor) values ($1::uuid, 'sync_run', 'AUD', 100)", world.a)
            await wallet.debit_usage(conn, world.a, event_type="sync_run", quantity=12, currency=CURRENCY, key="spent")      # 1200 gone, 800 left
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1500))
        mid, row_mid = await counts(rig.db, world.a), await dispute_row(rig, world.a)
        await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1500, status="lost"))
        return mid, row_mid, await counts(rig.db, world.a), await reconciled(rig, world.a)
    mid, row_mid, end, rec = with_rig(go)
    assert mid["spendable"] == 0 and (row_mid["held_minor"], row_mid["shortfall_minor"]) == (800, 700)
    assert end["spendable"] == 0 and rec.ok


def test_a_warning_inquiry_moves_no_money_and_its_closing_is_recorded(world):
    async def go(rig):
        pi = await paid(rig, world.a, 1000, "pay-warn")
        opened = await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1000, status="warning_needs_response"))
        mid = await counts(rig.db, world.a)
        closed = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1000, status="warning_closed"))
        return opened, mid, closed, await counts(rig.db, world.a), await dispute_row(rig, world.a)
    opened, mid, closed, end, row = with_rig(go)
    assert opened.status == closed.status == "processed" and mid["spendable"] == end["spendable"] == 1000 and (row["outcome"], row["held_minor"]) == ("closed", 0)


def test_an_inquiry_that_becomes_a_chargeback_takes_the_credit_once_and_losing_it_writes_it_off(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-escalated")
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1500, status="warning_needs_response"))
        still = await deliver(rig, rig.events.dispute("charge.dispute.updated", pi, 1500, status="warning_under_review"))
        taken = await deliver(rig, rig.events.dispute("charge.dispute.funds_withdrawn", pi, 1500))
        again = await deliver(rig, rig.events.dispute("charge.dispute.updated", pi, 1500, status="under_review"))
        mid = await counts(rig.db, world.a)
        await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1500, status="lost"))
        return still, taken, again, mid, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a), await balances(rig, world.a)
    still, taken, again, mid, end, row, rec, bal = with_rig(go)
    assert (still.status, taken.status, again.status) == ("ignored", "processed", "ignored")
    assert mid["spendable"] == end["spendable"] == 500 and (row["held_minor"], row["outcome"]) == (1500, "lost") and rec.ok and bal["disputes"] == 0


def test_a_lost_closing_that_is_the_first_word_of_the_chargeback_still_takes_the_credit(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-warn-lost")
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 2000, status="warning_needs_response"))
        closed = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 2000, status="lost"))
        return closed, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a)
    closed, c, row, rec = with_rig(go)
    assert closed.status == "processed" and c["spendable"] == 0 and (row["held_minor"], row["outcome"]) == (2000, "lost") and rec.ok


def test_a_change_that_beats_the_opening_waits_for_it(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-early-change")
        early = await deliver(rig, rig.events.dispute("charge.dispute.updated", pi, 900))
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 900, status="warning_needs_response"))
        return early, await counts(rig.db, world.a), await dispute_row(rig, world.a)
    early, c, row = with_rig(go)
    assert early.status == "held" and c["spendable"] == 1100 and (row["status"], row["held_minor"]) == ("needs_response", 900)


# ---- authenticity and replay ----------------------------------------------------------------------------------------------------------

def test_a_tampered_stale_or_wrongly_signed_dispute_is_refused_and_writes_nothing(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-forged")
        event = rig.events.dispute("charge.dispute.created", pi, 1500)
        body, header = rig.events.signed(event)
        tampered = body.replace(b'"amount":1500', b'"amount":1999')
        stale_body, stale_header = rig.events.signed(event, timestamp=NOW - 3600)
        other_body, other_header = Events(("some-other-secret",)).signed(event)
        before = await counts(rig.db, world.a)
        answers = [await webhooks.handle_http(rig.db, rig.router, p, h, SECRETS) for p, h in ((tampered, header), (stale_body, stale_header), (other_body, other_header), (body, None))]
        return answers, before, await counts(rig.db, world.a), await dispute_row(rig, world.a)
    answers, before, after, row = with_rig(go)
    assert all(code == 400 for code, _ in answers) and after == before and row is None


def test_a_replayed_event_id_a_second_event_object_and_ten_concurrent_copies_hold_the_credit_once(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-dup")
        event = rig.events.dispute("charge.dispute.created", pi, 1000)
        body, header = rig.events.signed(event)
        got = await asyncio.gather(*[webhooks.receive(rig.db, rig.router, body, header, SECRETS) for _ in range(10)], return_exceptions=True)
        again = await deliver(rig, event)
        other_object = await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1000))            # a new event id for the same dp_ id
        return got, again, other_object, await counts(rig.db, world.a), await reconciled(rig, world.a)
    got, again, other_object, c, rec = with_rig(go, size=12)
    assert [g for g in got if isinstance(g, Exception)] == [] and sorted(g.status for g in got).count("processed") == 1
    assert again.status == "duplicate" and other_object.status == "ignored" and c["spendable"] == 1000 and rec.ok
    assert c["billing_transaction"] == 2 and c["billing_webhook_event"] == 3


def test_a_second_closed_event_object_for_a_dispute_that_is_already_closed_moves_nothing(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-twice")
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1500))
        first = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1500, status="won"))
        second = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1500, status="won"))        # a new event id, the same dp_ id
        return first, second, await counts(rig.db, world.a), await reconciled(rig, world.a)
    first, second, c, rec = with_rig(go)
    assert first.status == "processed" and second.status == "ignored" and c["spendable"] == 2000 and c["billing_transaction"] == 3 and rec.ok


# ---- order ----------------------------------------------------------------------------------------------------------------------------

def test_a_closed_that_beats_its_created_is_held_and_applied_when_the_created_lands(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-late")
        early = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 1200, status="won"))
        spend_early = (await counts(rig.db, world.a))["spendable"]
        opened = await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 1200))
        async with rig.db.tenant(world.a) as conn:
            stored = [(r["event_type"], r["status"]) for r in await conn.fetch("select * from billing_webhook_event order by id")]
        return early, spend_early, opened, stored, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a)
    early, spend_early, opened, stored, c, row, rec = with_rig(go)
    assert early.status == "held" and spend_early == 2000 and opened.status == "processed"
    assert stored[-2:] == [("charge.dispute.closed", "processed"), ("charge.dispute.created", "processed")] and row["outcome"] == "won" and c["spendable"] == 2000 and rec.ok


def test_a_dispute_that_beats_its_payment_is_held_and_applied_when_the_payment_succeeds(world):
    async def go(rig):
        res, _ = await topup_via_provider(rig, world.a, 2000, "pay-ahead", deliver=False)
        early = await deliver(rig, rig.events.dispute("charge.dispute.created", res.provider_payment_id, 800))
        ok = await deliver(rig, rig.events.payment_intent("payment_intent.succeeded", rig.fake.payment_intents[res.provider_payment_id]))
        return early, ok, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a)
    early, ok, c, row, rec = with_rig(go)
    assert early.status == "held" and ok.status == "processed" and row["held_minor"] == 800 and c["spendable"] == 1200 and rec.ok


def test_a_dispute_for_a_payment_of_ours_that_does_not_exist_is_answered_503_so_stripe_sends_it_again(world):
    async def go(rig):
        body, header = rig.events.signed(rig.events.dispute("charge.dispute.created", "pi_nobody_knows", 500))
        return await webhooks.handle_http(rig.db, rig.router, body, header, SECRETS), await counts(rig.db, world.a)
    (code, answer), c = with_rig(go)
    assert code == 503 and c["billing_webhook_event"] == 0 and "received" not in answer


# ---- a fault between the claim and the ledger lines -------------------------------------------------------------------------------------

def test_a_fault_after_the_claim_does_not_lose_the_dispute_because_the_claim_rolls_back_and_the_retry_applies_it(world, monkeypatch):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-crash")
        event = rig.events.dispute("charge.dispute.created", pi, 1000)
        body, header = rig.events.signed(event)
        real = ledger.post

        async def boom(conn, tenant_id, **kw):
            await real(conn, tenant_id, **kw)                   # the hold is written ...
            raise RuntimeError("the connection dropped")        # ... and then the process dies before the answer

        monkeypatch.setattr(ledger, "post", boom)
        with pytest.raises(RuntimeError):
            await webhooks.receive(rig.db, rig.router, body, header, SECRETS)
        after_fault, row_fault = await counts(rig.db, world.a), await dispute_row(rig, world.a)
        monkeypatch.setattr(ledger, "post", real)
        retry = await webhooks.receive(rig.db, rig.router, body, header, SECRETS)
        return after_fault, row_fault, retry, await counts(rig.db, world.a), await dispute_row(rig, world.a), await reconciled(rig, world.a)
    after_fault, row_fault, retry, c, row, rec = with_rig(go)
    assert after_fault["billing_webhook_event"] == 1 and after_fault["spendable"] == 2000 and row_fault is None          # only the top-up's event is there: the dispute's claim was rolled back
    assert retry.status == "processed" and row["held_minor"] == 1000 and c["spendable"] == 1000 and c["billing_webhook_event"] == 2 and rec.ok


# ---- dead letters and the audit trail ---------------------------------------------------------------------------------------------------

def test_a_malformed_dispute_is_dead_lettered_with_a_notice_and_a_replay_does_not_try_it_again(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-bad")
        event = rig.events.dispute("charge.dispute.created", pi, 1000)
        del event["data"]["object"]["amount"]
        first = await deliver(rig, event)
        again = await deliver(rig, event)
        async with rig.db.tenant(world.a) as conn:
            notes = [r["kind"] for r in await conn.fetch("select kind from billing_notification")]
        return first, again, await webhooks.dead_letters(rig.db, world.a), await counts(rig.db, world.a), notes, await audit(rig, world.a)
    first, again, dead, c, notes, trail = with_rig(go)
    assert first.status == "dead" and "malformed" in first.detail and again.status == "duplicate" and c["spendable"] == 2000
    assert [d["event_type"] for d in dead] == ["charge.dispute.created"] and notes == ["dead_letter"] and trail[-1][1] == "dead"


def test_an_event_that_stays_held_is_dead_lettered_after_five_tries_and_requeue_gives_it_a_fresh_count(world):
    async def go(rig):
        pi = await paid(rig, world.a, 2000, "pay-wait")
        first = await deliver(rig, rig.events.dispute("charge.dispute.closed", pi, 900, status="won"))        # held: no opening recorded
        moved = []
        for _ in range(webhooks.MAX_ATTEMPTS):
            moved += await webhooks.reprocess_held(rig.db, world.a)
        dead = await webhooks.dead_letters(rig.db, world.a)
        nothing = await webhooks.reprocess_held(rig.db, world.a)
        early = await webhooks.requeue_dead(rig.db, world.a, first.event_id)          # the cause is still there: held again with a fresh count, not dead on the first try
        await deliver(rig, rig.events.dispute("charge.dispute.created", pi, 900))      # the opening lands and the closing applies by itself
        gone = await webhooks.requeue_dead(rig.db, world.a, first.event_id)
        missing = await webhooks.requeue_dead(rig.db, world.a, "evt_never_stored")
        return first, moved, dead, nothing, early, gone, missing, await webhooks.dead_letters(rig.db, world.a), await dispute_row(rig, world.a), await counts(rig.db, world.a), await reconciled(rig, world.a)
    first, moved, dead, nothing, early, gone, missing, dead_after, row, c, rec = with_rig(go)
    assert first.status == "held" and [m.status for m in moved] == ["dead"] and len(dead) == 1 and nothing == []
    assert early.status == "held" and gone is None and missing is None and dead_after == [] and row["outcome"] == "won" and c["spendable"] == 2000 and rec.ok


def test_every_attempt_leaves_an_audit_row_for_a_dispute_a_refund_and_a_cancellation_and_the_trail_cannot_be_edited(world):
    async def go(rig):
        pi = await paid(rig, world.a, 3000, "pay-audit")
        start = datetime.now(timezone.utc) - timedelta(days=10)
        async with rig.db.tenant(world.a) as conn:
            await subscriptions.start_subscription(conn, world.a, plan_code="starter", provider_customer_id="cus_a", provider_subscription_id="sub_a",
                                                   period_start=start, period_end=start + timedelta(days=30))
        events = [rig.events.dispute("charge.dispute.created", pi, 1000), rig.events.charge_refunded(pi, 3000, 500, "aud"),
                  rig.events.subscription("customer.subscription.deleted", "sub_a", "cus_a", "canceled")]
        for event in events:
            await deliver(rig, event)
        trail = await audit(rig, world.a)
        errors = []
        async with rig.db.tenant(world.a) as conn:
            for sql in ("update billing_webhook_audit set status = 'dead'", "delete from billing_webhook_audit"):
                try:
                    async with conn.transaction():
                        await conn.execute(sql)
                except asyncpg.InsufficientPrivilegeError as exc:
                    errors.append(type(exc).__name__)
            sub = await conn.fetchval("select status from billing_subscription")
        async with rig.db.tenant(world.b) as conn:
            b_sees = (await conn.fetchval("select count(*) from billing_webhook_audit"), await conn.fetchval("select count(*) from billing_dispute"))
        return events, trail, errors, sub, b_sees
    events, trail, errors, sub, b_sees = with_rig(go)
    assert [t[0] for t in trail[-3:]] == [e["id"] for e in events] and all(t[1] == "processed" for t in trail[-3:]) and sub == "canceled"
    assert errors == ["InsufficientPrivilegeError"] * 2 and b_sees == (0, 0)


# ---- seeded worlds --------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(25))
def test_seeded_worlds_of_late_repeated_and_reordered_dispute_events_end_with_the_model_wallet_and_balanced_books(world, seed):
    rnd = random.Random(seed)

    async def go(rig):
        payments_ = []
        for i in range(rnd.randint(1, 3)):
            amount = rnd.choice([1000, 2500, 4000])
            payments_.append((await paid(rig, world.a, amount, "pay-%d-%d" % (seed, i)), amount, rnd.randint(1, amount), rnd.choice(["won", "lost"])))
        events, expected = [], sum(a for _, a, _, _ in payments_)
        for n, (pi, _a, disputed, outcome) in enumerate(payments_):
            did = "dp_world%d_%d" % (seed, n)
            events.append(rig.events.dispute("charge.dispute.created", pi, disputed, dispute_id=did))
            events.append(rig.events.dispute("charge.dispute.closed", pi, disputed, dispute_id=did, status=outcome))
            if outcome == "lost":
                expected -= disputed
        events += [rnd.choice(events) for _ in range(rnd.randint(0, 3))]                     # repeats of an event id
        rnd.shuffle(events)
        for event in events:
            await deliver(rig, event)
        for _ in range(3):
            await webhooks.reprocess_held(rig.db, world.a)
        async with rig.db.tenant(world.a) as conn:
            rows = await conn.fetch("select outcome, held_minor from billing_dispute")
        return expected, await counts(rig.db, world.a), rows, len(payments_), await reconciled(rig, world.a)
    expected, c, rows, n, rec = with_rig(go)
    assert len(rows) == n and all(r["outcome"] in ("won", "lost") for r in rows) and c["spendable"] == expected and rec.ok
