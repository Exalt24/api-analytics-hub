"""The outbound dispatcher: one queue, several providers, a rate limit per provider, and a failure policy that never texts a person twice.

Pure logic with an injected clock and random source, so every rule is tested without sleeping. A provider is anything with `send(message)`;
`SmppProvider` wraps the SMPP client. The queue here is in memory: `service.py` keeps the durable outbox in Postgres (read with `FOR UPDATE SKIP LOCKED`, one
row per message key) and hands what it claimed to this queue.

Rules, each tested:

  * A message key is accepted once. Enqueueing it again (a retried API call, a replayed webhook) does nothing.
  * Each provider has a token bucket sized in submit_sm per second. A segment costs one token; a message needing more tokens than the burst
    is charged the burst, so it can still go.
  * The cheapest provider that is up and has tokens takes the message. A provider that answers "throttled" is paused for the time it names (or a
    default) and the message goes to the next one in the same pass without using up one of its attempts.
  * A temporary failure retries with exponential backoff and jitter on any provider; after `max_attempts` it is a dead letter. Several failures
    in a row open a breaker that stops sending to that provider for a cooldown.
  * A permanent refusal is a dead letter at once and is never retried.
  * A provider that cannot be reached (no connection, no bind) has taken nothing, so the message keeps its attempts and waits while that provider
    rests. How long it may wait is for the owner of the queue (service.py).
  * "No answer" is UNKNOWN: the message may be queued at the provider, so it is never retried automatically, and it waits for a receipt or a person.
  * A delivery receipt is matched to its message by provider and message id, ignoring zero padding. A failed receipt is recorded, never auto-resent,
    because the first copy might still arrive.
"""
from __future__ import annotations

import heapq
import itertools
import random
from dataclasses import dataclass, field
from typing import Callable, Protocol

from . import segments, smpp


#: The detail of a message that waits because no connection to a provider could be made.
UNREACHABLE = "provider_unreachable"


@dataclass
class Message:
    key: str
    tenant_id: str
    from_number: str
    to_number: str
    text: str
    attempts: int = 0
    not_before: float = 0.0
    state: str = "queued"      # queued, sent, delivered, undelivered, dead, unknown
    provider: str | None = None
    part_ids: tuple[str, ...] = ()        # one provider message id per segment, in order
    delivered_ids: set[str] = field(default_factory=set)
    detail: str = ""
    cost_minor: int = 0


@dataclass(frozen=True)
class Result:
    kind: str                  # accepted, throttled, temporary, permanent, unknown, unreachable
    provider_message_ids: tuple[str, ...] = ()
    retry_after: float = 0.0
    detail: str = ""


class Provider(Protocol):
    name: str
    cost_per_segment_minor: int
    mps: float
    burst: int

    def send(self, message: Message) -> Result: ...


class TokenBucket:
    def __init__(self, rate: float, burst: int, clock: Callable[[], float]):
        if rate <= 0 or burst < 1:
            raise ValueError("a bucket needs a positive rate and a burst of at least 1")
        self.rate, self.burst, self._clock = rate, burst, clock
        self._tokens = float(burst)
        self._stamp = clock()

    def _refill(self) -> None:
        now = self._clock()
        self._tokens = min(float(self.burst), self._tokens + (now - self._stamp) * self.rate)
        self._stamp = now

    def can_take(self, n: int) -> bool:
        self._refill()
        return self._tokens >= min(n, self.burst)

    def take(self, n: int) -> None:
        self._refill()
        self._tokens -= min(n, self.burst)


def _norm(message_id: str) -> str:
    return message_id.lstrip("0").lower()


@dataclass
class _Slot:
    provider: Provider
    bucket: TokenBucket
    paused_until: float = 0.0
    failures: int = 0
    down_until: float = 0.0


class Dispatcher:
    def __init__(self, providers: list[Provider], *, clock: Callable[[], float], rng: random.Random | None = None, max_attempts: int = 5,
                 base_backoff: float = 2.0, max_backoff: float = 300.0, default_pause: float = 1.0, breaker_threshold: int = 3,
                 breaker_cooldown: float = 30.0):
        if not providers:
            raise ValueError("a dispatcher needs at least one provider")
        self._clock = clock
        self._rng = rng or random.Random()
        self.max_attempts, self.base_backoff, self.max_backoff = max_attempts, base_backoff, max_backoff
        self.default_pause, self.breaker_threshold, self.breaker_cooldown = default_pause, breaker_threshold, breaker_cooldown
        self._slots = {p.name: _Slot(p, TokenBucket(p.mps, p.burst, clock)) for p in providers}
        self._heap: list[tuple[float, int, str]] = []
        self._counter = itertools.count()
        self.messages: dict[str, Message] = {}
        self._by_provider_id: dict[tuple[str, str], str] = {}
        self.dead_letters: list[Message] = []

    # -- intake
    def enqueue(self, message: Message) -> bool:
        """False when this key was already accepted: the second call changes nothing."""
        if message.key in self.messages:
            return False
        message.not_before = max(message.not_before, self._clock())
        self.messages[message.key] = message
        heapq.heappush(self._heap, (message.not_before, next(self._counter), message.key))
        return True

    def queued(self) -> int:
        return sum(1 for m in self.messages.values() if m.state == "queued")

    def clear(self) -> None:
        """Forget every message. The rate limits, pauses and breakers of the providers stay as they are."""
        self._heap.clear()
        self.messages.clear()
        self._by_provider_id.clear()
        self.dead_letters.clear()

    def adopt(self, message: Message) -> None:
        """Take a message a provider already accepted, so that its delivery receipts can be matched to it."""
        self.messages[message.key] = message
        for pid in message.part_ids:
            self._by_provider_id[(message.provider, _norm(pid))] = message.key

    # -- the pass
    def run_once(self) -> int:
        """Send what is due and allowed. Returns how many messages reached a provider. Messages that cannot go yet stay queued."""
        sent = 0
        deferred: list[tuple[float, int, str]] = []
        while self._heap and self._heap[0][0] <= self._clock():
            entry = heapq.heappop(self._heap)
            msg = self.messages[entry[2]]
            if msg.state != "queued":
                continue
            outcome = self._try(msg)
            if outcome == "sent":
                sent += 1
            elif outcome == "wait":
                deferred.append(entry)
                break   # every provider is paused, down or out of tokens: the rest of the queue would meet the same wall
        for entry in deferred:
            heapq.heappush(self._heap, entry)
        return sent

    def _usable(self, n_segments: int, tried: set[str]) -> list[_Slot]:
        now = self._clock()
        slots = [s for s in self._slots.values() if s.provider.name not in tried and s.paused_until <= now and s.down_until <= now and s.bucket.can_take(n_segments)]
        return sorted(slots, key=lambda s: (s.provider.cost_per_segment_minor, s.provider.name))

    def _try(self, msg: Message) -> str:
        n = segments.count(msg.text)
        tried: set[str] = set()
        while True:
            usable = self._usable(n, tried)
            # a text partly accepted by one link is finished on that link: another would send the person the first part again
            holder = next((s for s in self._slots.values() if getattr(s.provider, "holds", lambda _: False)(msg.key)), None)
            if holder:
                usable = [s for s in usable if s is holder]
                if not usable:
                    # later than now, so this pass moves on to the texts behind it
                    msg.not_before = max(holder.paused_until, holder.down_until, self._clock() + 1.0)
                    heapq.heappush(self._heap, (msg.not_before, next(self._counter), msg.key))
                    return "retry"
            if not usable:
                return "wait" if not tried else self._after_all_tried(msg)
            slot = usable[0]
            tried.add(slot.provider.name)
            slot.bucket.take(n)
            result = slot.provider.send(msg)
            now = self._clock()
            if result.kind == "accepted":
                slot.failures = 0
                msg.detail = ""
                msg.state, msg.provider, msg.part_ids = "sent", slot.provider.name, result.provider_message_ids
                msg.cost_minor = n * slot.provider.cost_per_segment_minor
                for pid in result.provider_message_ids:
                    self._by_provider_id[(slot.provider.name, _norm(pid))] = msg.key
                return "sent"
            if result.kind == "throttled":
                slot.paused_until = now + (result.retry_after or self.default_pause)
                continue
            if result.kind == "unreachable":
                slot.down_until = now + self.breaker_cooldown
                msg.detail = UNREACHABLE
                continue
            if result.kind == "permanent":
                self._dead(msg, "rejected by %s: %s" % (slot.provider.name, result.detail))
                return "dead"
            if result.kind == "unknown":
                msg.state, msg.provider, msg.detail = "unknown", slot.provider.name, result.detail
                return "unknown"
            # temporary
            slot.failures += 1
            if slot.failures >= self.breaker_threshold:
                slot.down_until = now + self.breaker_cooldown
                slot.failures = 0
            msg.attempts += 1
            msg.detail = result.detail
            if msg.attempts >= self.max_attempts:
                self._dead(msg, "gave up after %d attempts: %s" % (msg.attempts, result.detail))
                return "dead"
            self._requeue_later(msg)
            return "retry"

    def _after_all_tried(self, msg: Message) -> str:
        """Every provider that could take it was tried and paused: the message goes back unchanged and waits for one to open."""
        msg.not_before = self._clock()
        heapq.heappush(self._heap, (msg.not_before, next(self._counter), msg.key))
        return "retry"

    def _requeue_later(self, msg: Message) -> None:
        delay = min(self.max_backoff, self.base_backoff * 2 ** (msg.attempts - 1))
        msg.not_before = self._clock() + delay * (0.5 + self._rng.random() / 2)
        heapq.heappush(self._heap, (msg.not_before, next(self._counter), msg.key))

    def _dead(self, msg: Message, why: str) -> None:
        msg.state, msg.detail = "dead", why
        self.dead_letters.append(msg)

    # -- receipts
    def on_receipt(self, provider: str, receipt: smpp.Receipt) -> Message | None:
        """A joined message has one id and one receipt per segment: it is delivered when every segment's receipt says so, and undelivered the
        moment one says otherwise. The same receipt twice changes nothing."""
        key = self._by_provider_id.get((provider, _norm(receipt.message_id)))
        if key is None:
            return None
        msg = self.messages[key]
        matched = next((pid for pid in msg.part_ids if smpp.same_message_id(pid, receipt.message_id)), None)
        if matched is None or msg.state in ("delivered", "undelivered"):
            return msg
        if receipt.stat == "DELIVRD":
            msg.delivered_ids.add(matched)
            if len(msg.delivered_ids) == len(msg.part_ids):
                msg.state = "delivered"
        elif receipt.stat in smpp.FINAL_STATS:
            msg.state, msg.detail = "undelivered", "%s err:%s" % (receipt.stat, receipt.err)
        return msg


# ---------------------------------------------------------------- the SMPP adapter

@dataclass
class SmppProvider:
    """Wraps a bound SmppClient. A message that was partly accepted is continued, never repeated."""
    name: str
    client: smpp.SmppClient
    cost_per_segment_minor: int
    mps: float
    burst: int
    _progress: dict[str, tuple[int, list[smpp.Submitted]]] = field(default_factory=dict)

    def send(self, message: Message) -> Result:
        sar, done = self._progress.get(message.key, (None, []))
        try:
            if not self.client.bound:
                self.client.bind()
        except (smpp.SmppError, OSError, TimeoutError) as exc:
            # nothing was submitted, so waiting and trying again cannot text anyone twice
            self.client.close()
            return Result("unreachable", detail=type(exc).__name__)
        try:
            accepted = self.client.submit(message.from_number, message.to_number, message.text, sar_reference=sar,
                                          skip_parts=frozenset(s.part for s in done))
        except smpp.Throttled as exc:
            self._remember(message.key, done, exc.accepted)
            return Result("throttled", detail=str(exc))
        except smpp.SubmitFailed as exc:
            self._remember(message.key, done, exc.accepted)
            if exc.status == smpp.ESME_RSUBMITFAIL:
                return Result("temporary", detail=str(exc))
            return Result("permanent", detail=str(exc))
        except smpp.SubmitUnknown as exc:
            self._remember(message.key, done, exc.accepted)
            return Result("unknown", detail=str(exc))
        except (smpp.Disconnected, smpp.ProtocolError, OSError, TimeoutError) as exc:
            # the link dropped after a submit_sm was written: the SMSC may hold the text, so it is never sent again by itself
            self.client.close()
            return Result("unknown", detail="the link dropped (%s)" % type(exc).__name__)
        except Exception as exc:  # noqa: BLE001  one text that fails in an unforeseen way does not leave the ones behind it unsent
            self.client.close()
            return Result("unknown", detail="the send failed (%s)" % type(exc).__name__)
        everything = sorted(done + accepted, key=lambda s: s.part)
        self._progress.pop(message.key, None)
        return Result("accepted", tuple(s.message_id for s in everything))

    def held(self, key: str) -> dict | None:
        """What is needed to finish a partly accepted text after the process has been started again."""
        sar, done = self._progress.get(key, (None, []))
        return {"provider": self.name, "sar": sar, "parts": [[s.part, s.message_id, s.sequence] for s in done]} if done else None

    def restore(self, key: str, held: dict) -> None:
        self._progress[key] = (held["sar"], [smpp.Submitted(message_id, sequence, part) for part, message_id, sequence in held["parts"]])

    def holds(self, key: str) -> bool:
        """True when this link has accepted part of that text already."""
        return bool(self._progress.get(key, (None, []))[1])

    def _remember(self, key: str, done: list[smpp.Submitted], new: list[smpp.Submitted]) -> None:
        self._progress[key] = (self.client.last_sar_reference, done + new)
