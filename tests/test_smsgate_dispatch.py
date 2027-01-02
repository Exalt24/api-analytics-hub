"""The dispatcher: routing, rate limits, retry policy, receipts, and one end-to-end run through the SMPP client and the stand-in SMSC.

The property run at the bottom is the one that matters: seeded random worlds with several providers that throttle, fail, refuse and go quiet, a queue
that is fed duplicate keys, and a clock that moves in random steps. After every step the invariants hold, and at the end every message is finished.
"""
from __future__ import annotations

import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.smsgate import dispatch, segments, smpp  # noqa: E402
from app.smsgate.dispatch import Dispatcher, Message, Result  # noqa: E402
from smsc_stand_in import StandInSmsc  # noqa: E402

FROM = "+1" + "555" + "010" + "0199"
TO = "+63" + "917" + "000" + "0000"


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@dataclass
class Fake:
    """A provider that answers from a script, then with `after` forever."""
    name: str
    cost_per_segment_minor: int = 10
    mps: float = 5.0
    burst: int = 5
    script: list[Result] = field(default_factory=list)
    after: Result = field(default_factory=lambda: Result("accepted", ("1",)))
    calls: list[tuple[str, float]] = field(default_factory=list)
    outcomes: list[tuple[str, str]] = field(default_factory=list)       # (key, result kind) in call order
    log: list[tuple[str, str]] | None = None                            # one list shared by every provider: (key, kind) in true call order
    clock: Clock | None = None
    _n: int = 0

    def send(self, message: Message) -> Result:
        self.calls.append((message.key, self.clock() if self.clock else 0.0))
        r = self.script.pop(0) if self.script else self.after
        if r.kind == "accepted" and r.provider_message_ids == ("1",):
            self._n += 1
            segs = segments.count(message.text)
            r = Result("accepted", tuple("%s-%d-%d" % (self.name, self._n, i) for i in range(segs)))
        self.outcomes.append((message.key, r.kind))
        if self.log is not None:
            self.log.append((message.key, r.kind))
        return r


def msg(key: str, text: str = "hello") -> Message:
    return Message(key, "t1", FROM, TO, text)


def make(providers, clock=None, **kw):
    clock = clock or Clock()
    for p in providers:
        p.clock = clock
    return Dispatcher(providers, clock=clock, rng=random.Random(1), **kw), clock


def test_the_same_key_is_accepted_once():
    d, _ = make([Fake("a")])
    assert d.enqueue(msg("k1")) is True
    assert d.enqueue(msg("k1")) is False
    assert d.run_once() == 1
    assert d.enqueue(msg("k1")) is False
    assert d.run_once() == 0 and len(d._slots["a"].provider.calls) == 1


def test_the_cheapest_provider_takes_the_message_and_ties_go_by_name():
    a, b, c = Fake("alpha", 30), Fake("bravo", 10), Fake("charlie", 10)
    d, _ = make([a, b, c])
    d.enqueue(msg("k1"))
    d.run_once()
    assert [len(p.calls) for p in (a, b, c)] == [0, 1, 0]
    assert d.messages["k1"].cost_minor == 10 and d.messages["k1"].provider == "bravo"


def test_cost_is_per_segment():
    d, _ = make([Fake("a", 7)])
    d.enqueue(msg("k1", "x" * 400))
    d.run_once()
    assert d.messages["k1"].cost_minor == 7 * 3


def test_a_throttled_provider_is_paused_and_the_message_goes_to_the_next_without_using_an_attempt():
    cheap = Fake("cheap", 1, script=[Result("throttled", retry_after=20.0)])
    dear = Fake("dear", 9)
    d, clock = make([cheap, dear])
    d.enqueue(msg("k1"))
    d.run_once()
    m = d.messages["k1"]
    assert m.provider == "dear" and m.attempts == 0 and len(cheap.calls) == 1
    d.enqueue(msg("k2"))
    d.run_once()
    assert len(cheap.calls) == 1 and d.messages["k2"].provider == "dear"        # still paused
    clock.t += 21
    d.enqueue(msg("k3"))
    d.run_once()
    assert d.messages["k3"].provider == "cheap"


def test_when_every_provider_is_paused_the_message_waits_and_is_not_lost():
    only = Fake("only", script=[Result("throttled", retry_after=10.0)])
    d, clock = make([only])
    d.enqueue(msg("k1"))
    assert d.run_once() == 0 and d.messages["k1"].state == "queued"
    clock.t += 11
    assert d.run_once() == 1 and d.messages["k1"].state == "sent"


def test_a_temporary_failure_retries_after_a_backoff_and_counts_the_attempt():
    p = Fake("p", script=[Result("temporary", detail="timeout")])
    d, clock = make([p], base_backoff=10.0)
    d.enqueue(msg("k1"))
    d.run_once()
    m = d.messages["k1"]
    assert m.state == "queued" and m.attempts == 1 and 5.0 <= m.not_before - clock.t <= 10.0
    assert d.run_once() == 0
    clock.t += 11
    assert d.run_once() == 1 and m.state == "sent"


def test_backoff_doubles_and_is_capped():
    p = Fake("p", after=Result("temporary", detail="down"))
    d, clock = make([p], base_backoff=2.0, max_backoff=20.0, max_attempts=9, breaker_threshold=99)
    d.enqueue(msg("k1"))
    delays = []
    for _ in range(6):
        d.run_once()
        delays.append(d.messages["k1"].not_before - clock.t)
        clock.t = d.messages["k1"].not_before
    assert all(a <= b for a, b in zip([1, 2, 4, 8, 10, 10], [x for x in delays])), delays
    assert max(delays) <= 20.0


def test_after_max_attempts_it_is_a_dead_letter_and_not_tried_again():
    p = Fake("p", after=Result("temporary", detail="boom"))
    d, clock = make([p], max_attempts=3, breaker_threshold=99)
    d.enqueue(msg("k1"))
    for _ in range(6):
        d.run_once()
        clock.t += 1000
    m = d.messages["k1"]
    assert m.state == "dead" and m.attempts == 3 and len(p.calls) == 3 and d.dead_letters == [m] and "gave up" in m.detail


def test_a_permanent_refusal_is_dead_at_once_and_never_retried():
    p = Fake("p", script=[Result("permanent", detail="bad destination")])
    d, clock = make([p])
    d.enqueue(msg("k1"))
    d.run_once()
    clock.t += 10_000
    d.run_once()
    assert d.messages["k1"].state == "dead" and len(p.calls) == 1 and "bad destination" in d.messages["k1"].detail


def test_an_unknown_outcome_is_never_retried_automatically():
    p = Fake("p", script=[Result("unknown", detail="no answer")])
    other = Fake("q", 99)
    d, clock = make([p, other])
    d.enqueue(msg("k1"))
    d.run_once()
    clock.t += 10_000
    d.run_once()
    assert d.messages["k1"].state == "unknown" and len(p.calls) == 1 and len(other.calls) == 0


def test_the_breaker_opens_after_consecutive_failures_and_closes_after_the_cooldown():
    flaky = Fake("flaky", 1, after=Result("temporary", detail="x"))
    steady = Fake("steady", 5)
    d, clock = make([flaky, steady], breaker_threshold=3, breaker_cooldown=60.0, max_attempts=50, base_backoff=0.001)
    for i in range(3):
        d.enqueue(msg("k%d" % i))
        d.run_once()
        clock.t += 1
    assert len(flaky.calls) == 3
    d.enqueue(msg("after"))
    clock.t += 1
    d.run_once()
    assert d.messages["after"].provider == "steady"                    # flaky is down
    flaky.after = Result("accepted", ("1",))
    clock.t += 61
    d.enqueue(msg("later"))
    d.run_once()
    assert d.messages["later"].provider == "flaky"


def test_the_token_bucket_limits_sends_per_second_and_refills_with_time():
    p = Fake("p", mps=2.0, burst=3)
    d, clock = make([p])
    for i in range(10):
        d.enqueue(msg("k%d" % i))
    assert d.run_once() == 3
    assert d.run_once() == 0
    clock.t += 1.0
    assert d.run_once() == 2
    clock.t += 100
    assert d.run_once() == 3                                           # refill is capped at the burst
    assert d.queued() == 2


def test_a_message_needing_more_segments_than_the_burst_is_charged_the_burst_and_still_goes():
    p = Fake("p", mps=1.0, burst=2)
    d, clock = make([p])
    d.enqueue(msg("big", "x" * 1000))        # 7 segments, charged the burst of 2
    assert d.run_once() == 1
    d.enqueue(msg("small"))
    assert d.run_once() == 0                 # the bucket was emptied by the big one
    clock.t += 1                             # one token back, and a one segment message needs one
    assert d.run_once() == 1


def test_a_receipt_marks_a_one_segment_message_delivered_and_a_repeat_changes_nothing():
    d, _ = make([Fake("a")])
    d.enqueue(msg("k1"))
    d.run_once()
    pid = d.messages["k1"].part_ids[0]
    r = smpp.Receipt(pid, 1, 1, "2612140600", "2612140601", "DELIVRD", "000", "")
    assert d.on_receipt("a", r).state == "delivered"
    again = smpp.Receipt(pid, 1, 0, "2612140600", "2612140601", "UNDELIV", "000", "")
    assert d.on_receipt("a", again).state == "delivered"


def test_a_joined_message_is_delivered_only_when_every_segment_is_and_undelivered_when_one_is_not():
    d, _ = make([Fake("a", burst=20)])
    d.enqueue(msg("ok", "y" * 400))
    d.enqueue(msg("bad", "z" * 400))
    d.run_once()
    ok, bad = d.messages["ok"], d.messages["bad"]
    assert len(ok.part_ids) == 3
    rec = lambda pid, stat: smpp.Receipt(pid, 1, 1 if stat == "DELIVRD" else 0, "x", "y", stat, "000", "")
    for pid in ok.part_ids[:2]:
        d.on_receipt("a", rec(pid, "DELIVRD"))
    assert ok.state == "sent"
    d.on_receipt("a", rec(ok.part_ids[2], "DELIVRD"))
    assert ok.state == "delivered"
    d.on_receipt("a", rec(bad.part_ids[0], "DELIVRD"))
    d.on_receipt("a", rec(bad.part_ids[1], "UNDELIV"))
    assert bad.state == "undelivered" and "UNDELIV" in bad.detail


def test_the_same_receipt_twice_does_not_deliver_a_joined_message_early():
    d, _ = make([Fake("a")])
    d.enqueue(msg("k", "y" * 400))
    d.run_once()
    m = d.messages["k"]
    r = smpp.Receipt(m.part_ids[0], 1, 1, "x", "y", "DELIVRD", "000", "")
    for _ in range(5):
        d.on_receipt("a", r)
    assert m.state == "sent"


def test_a_receipt_matches_through_zero_padding_but_not_across_providers_or_unknown_ids():
    a, b = Fake("a", 1), Fake("b", 9)
    d, _ = make([a, b])
    d.enqueue(msg("k1"))
    d.run_once()
    pid = d.messages["k1"].part_ids[0]                  # "a-1-0"
    r = smpp.Receipt("000" + pid, 1, 1, "x", "y", "DELIVRD", "000", "")
    assert d.on_receipt("b", r) is None                 # the same id on another provider is not ours
    assert d.on_receipt("a", smpp.Receipt("nope", 1, 1, "x", "y", "DELIVRD", "000", "")) is None
    assert d.on_receipt("a", r).state == "delivered"


def test_a_dispatcher_needs_a_provider():
    with pytest.raises(ValueError):
        Dispatcher([], clock=Clock())
    with pytest.raises(ValueError):
        dispatch.TokenBucket(0, 1, Clock())


# ---------------------------------------------------------------- through the real SMPP client

PASSWORD = "pw" + "-Zk3" + "q"


def test_end_to_end_a_throttled_joined_message_is_continued_not_repeated_and_its_receipts_deliver_it():
    with StandInSmsc(system_id="outbound", password=PASSWORD) as smsc:
        client = smpp.SmppClient("127.0.0.1", smsc.port, "outbound", PASSWORD, timeout=2.0)
        provider = dispatch.SmppProvider("smsc-1", client, cost_per_segment_minor=3, mps=50, burst=50)
        clock = Clock()
        d = Dispatcher([provider], clock=clock, rng=random.Random(2), default_pause=5.0)
        smsc.refuse_parts = {2}
        d.enqueue(Message("k1", "t1", FROM, TO, "e" * 500))               # four segments
        assert d.run_once() == 0 and d.messages["k1"].state == "queued"      # throttled: waits
        clock.t += 6
        assert d.run_once() == 1
        m = d.messages["k1"]
        assert m.state == "sent" and len(m.part_ids) == 4
        parts = sorted(r.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM][0] for r in smsc.received)
        assert parts == [1, 2, 3, 4]                                         # each part reached the SMSC once
        assert len({r.tlvs[smpp.TLV_SAR_MSG_REF_NUM] for r in smsc.received}) == 1     # and the SMSC sees one joined message, not two
        for event in client.receive(timeout=1.0):
            d.on_receipt("smsc-1", event)
        assert m.state == "delivered"
        client.close()


def test_end_to_end_a_provider_that_cannot_be_bound_holds_the_message_and_names_no_secret():
    with StandInSmsc(system_id="outbound", password=PASSWORD) as smsc:
        client = smpp.SmppClient("127.0.0.1", smsc.port, "outbound", "not-it", timeout=2.0)
        provider = dispatch.SmppProvider("smsc-1", client, 1, 10, 10)
        d, clock = make([provider], max_attempts=2, breaker_threshold=99)
        d.enqueue(Message("k1", "t1", FROM, TO, "hi"))
        d.run_once()
        clock.t += 1000
        d.run_once()
        m = d.messages["k1"]
        assert (m.state, m.attempts, m.detail) == ("queued", 0, "provider_unreachable")


def test_end_to_end_a_link_that_drops_after_the_submit_is_unknown_and_never_sent_again():
    with StandInSmsc(system_id="outbound", password=PASSWORD) as smsc:
        client = smpp.SmppClient("127.0.0.1", smsc.port, "outbound", PASSWORD, timeout=2.0)
        provider = dispatch.SmppProvider("smsc-1", client, 1, 10, 10)
        d, clock = make([provider])
        smsc.drop_on_submit = True
        d.enqueue(Message("k1", "t1", FROM, TO, "hi"))
        d.run_once()
        clock.t += 1000
        d.run_once()
        assert d.messages["k1"].state == "unknown" and len(smsc.sequences) == 1
        client.close()


def test_end_to_end_a_silent_smsc_leaves_the_message_unknown_and_sends_it_once():
    with StandInSmsc(system_id="outbound", password=PASSWORD) as smsc:
        client = smpp.SmppClient("127.0.0.1", smsc.port, "outbound", PASSWORD, timeout=0.4)
        provider = dispatch.SmppProvider("smsc-1", client, 1, 10, 10)
        d, clock = make([provider])
        client.bind()
        smsc.silent = True
        d.enqueue(Message("k1", "t1", FROM, TO, "hi"))
        d.run_once()
        clock.t += 1000
        d.run_once()
        assert d.messages["k1"].state == "unknown" and len(smsc.sequences) == 1


# ---------------------------------------------------------------- the property run

KINDS = ["accepted", "accepted", "accepted", "throttled", "temporary", "permanent", "unknown"]


@pytest.mark.parametrize("seed", range(60))
def test_property_random_worlds_keep_every_invariant_and_finish(seed):
    rng = random.Random(seed)
    clock = Clock(0.0)
    providers = []
    log: list[tuple[str, str]] = []
    for i in range(rng.randint(1, 3)):
        p = Fake("p%d" % i, cost_per_segment_minor=rng.randint(1, 9), mps=rng.choice([0.5, 2.0, 10.0]), burst=rng.randint(1, 6), clock=clock, log=log)
        calm_after = rng.randint(5, 40)
        p.after = Result("accepted", ("1",))
        p.script = [Result(rng.choice(KINDS), ("1",), retry_after=rng.choice([0.0, 3.0, 30.0]), detail="sim") if k != "accepted" else Result("accepted", ("1",))
                    for k in (rng.choice(KINDS) for _ in range(calm_after))]
        providers.append(p)
    d = Dispatcher(providers, clock=clock, rng=random.Random(seed), max_attempts=rng.randint(2, 6), breaker_threshold=rng.randint(2, 4),
                   breaker_cooldown=rng.choice([5.0, 40.0]))
    keys = ["k%d" % i for i in range(rng.randint(5, 40))]
    texts = {k: "t" * rng.choice([5, 170, 400, 900]) for k in keys}
    pending = list(keys) + rng.sample(keys, k=min(5, len(keys)))          # some keys are offered twice
    rng.shuffle(pending)
    offered: set[str] = set()
    for _ in range(400):
        for _ in range(rng.randint(0, 3)):
            if pending:
                k = pending.pop()
                assert d.enqueue(msg(k, texts[k])) == (k not in offered)     # a repeated key is refused, a new one taken
                offered.add(k)
        before = {k: m.state for k, m in d.messages.items()}
        d.run_once()
        clock.t += rng.choice([0.1, 0.5, 1.0, 5.0, 30.0])
        for k, m in d.messages.items():
            if before.get(k) in ("dead", "unknown"):
                assert m.state == before[k]                                   # a finished message never changes by running again
            assert m.attempts <= d.max_attempts
    for _ in range(400):                                                      # let everything drain
        d.run_once()
        clock.t += 50
    for k, m in d.messages.items():
        assert m.state in ("sent", "dead", "unknown"), (k, m.state)           # nothing is left queued
    # the sending rule for each key: a call after a terminal outcome (accepted, permanent, unknown) never happens
    for k in d.messages:
        kinds = [kind for kk, kind in log if kk == k]
        for i, kind in enumerate(kinds):
            if kind in ("accepted", "permanent", "unknown"):
                assert i == len(kinds) - 1, (k, kinds)
        assert kinds.count("accepted") <= 1
    # a sent message belongs to exactly one provider
    for m in d.messages.values():
        if m.state == "sent":
            assert m.provider and all(pid.startswith(m.provider + "-") for pid in m.part_ids)
    # a dead letter is on the list once
    assert len(d.dead_letters) == len({m.key for m in d.dead_letters}) == sum(1 for m in d.messages.values() if m.state == "dead")
    # the rate limit: a call takes at least one token, so calls never exceed the burst plus what the clock refilled
    for p in providers:
        if p.calls:
            assert len(p.calls) <= p.burst + p.mps * p.calls[-1][1] + 1e-6


def test_end_to_end_a_text_partly_accepted_is_finished_on_that_link_and_the_other_link_is_not_given_it():
    """The second link used to send the whole text, so the person received the first part twice."""
    with StandInSmsc(system_id="outbound", password=PASSWORD) as first, StandInSmsc(system_id="outbound", password=PASSWORD) as second:
        clients = [smpp.SmppClient("127.0.0.1", s.port, "outbound", PASSWORD, timeout=2.0) for s in (first, second)]
        providers = [dispatch.SmppProvider("smsc-%d" % i, c, cost_per_segment_minor=i, mps=50, burst=50) for i, c in enumerate(clients, start=1)]
        clock = Clock()
        d = Dispatcher(providers, clock=clock, rng=random.Random(2), default_pause=5.0)
        first.refuse_parts = {2}
        d.enqueue(Message("k1", "t1", FROM, TO, "e" * 200))
        assert d.run_once() == 0 and second.received == [], "held for the link that has part 1"
        clock.t += 6
        assert d.run_once() == 1 and d.messages["k1"].provider == "smsc-1"
        assert second.received == []
        assert sorted(r.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM][0] for r in first.received) == [1, 2]
        for c in clients:
            c.close()
