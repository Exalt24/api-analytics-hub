"""Order shipped -> 17TRACK register -> Klaviyo event -> ClickUp task, and the status pushes that come back.

One order is one run of three steps, each with its own safeguard against a repeat, so a run that stops half way is simply run again:

  1. 17TRACK register, with the order id as the `tag` (the page: "A tag you can note anything down with"; it comes back in every push). A number registered before answers `-18019901`, which the client
     counts as success. A number the vendor refuses for a reason only a person can fix (a bad format, a carrier it cannot detect, a missing field) is NOT sent to the customer: the run skips the Klaviyo
     event and opens a ClickUp task that says what to fix. A throttle, a lost answer or an out of quota account raises, and the finished steps are kept.
  2. Klaviyo `Order Shipped` event with `unique_id = shipped:<order id>`, so a repeat after a lost answer records nothing new. A customer who was told one number,
     or at one address, is told again when either is corrected (`shipped:<order id>:1`, `:2` and so on).
  3. ClickUp task found or created by the tag `order-<order id>` (the create call has no idempotency key, so the flow looks first).

A status push for a tracked number then does only what changes something: Delivered records a Klaviyo `Order Delivered` event and moves the task to the list's closed status; an exception or failed delivery comments once per
piece of carrier news (its status and the carrier's own time for it, so a second missed delivery is told again) and raises the task's priority; a stopped tracking comments. The same push twice does nothing the second time.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import httpx

from . import track17
from .clickup import ClickUpClient
from .errors import ApiError, OutcomeUnknown, RateLimitedError
from .klaviyo import KlaviyoClient

FIXABLE = {track17.INVALID, track17.NEEDS_CARRIER, track17.NEEDS_EXTRA}
URGENT = 1  # ClickUp priority 1 is "urgent" (the create page marks priority an integer; the meaning of the numbers is UNSTATED there, see docs/COMMERCE_TOOLS_SOURCES.md)
HIGH = 2
PROBLEM_STATUSES = {"Exception", "DeliveryFailure"}


def _down(exc: Exception) -> bool:
    """Whether the service itself failed (not reached, a fault of its own, asked us to wait), not the request."""
    if isinstance(exc, (OutcomeUnknown, RateLimitedError, httpx.HTTPError)):
        return True
    return isinstance(exc, ApiError) and (exc.retryable or exc.status >= 500)


@dataclass
class Shipment:
    order_id: str
    tracking_number: str
    email: str | None = None
    carrier: int | None = None
    value: float | None = None
    currency: str | None = None
    items: list[str] = field(default_factory=list)
    shipped_at_iso: str | None = None


class FlowState:
    """What each order has got through. In memory, or a JSON file when a path is given (rewritten whole after every change)."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.orders: dict[str, dict[str, Any]] = json.loads(self.path.read_text(encoding="utf-8")) if self.path and self.path.exists() else {}

    def get(self, order_id: str) -> dict[str, Any]:
        return self.orders.setdefault(order_id, {})

    def save(self) -> None:
        if self.path:
            self.path.write_text(json.dumps(self.orders, sort_keys=True), encoding="utf-8")


@dataclass
class RunResult:
    order_id: str
    registered: bool = False
    problem: str | None = None
    klaviyo_sent: bool = False
    task_id: str | None = None
    task_created: bool = False
    skipped: list[str] = field(default_factory=list)


class ShipFlow:
    def __init__(self, track: track17.Track17Client, klaviyo: KlaviyoClient | None, clickup: ClickUpClient, *, clickup_list_id: str, state: FlowState | None = None):
        """`klaviyo` is None for a shop that sends no customer events: the order is still tracked and still gets its task."""
        self.track, self.klaviyo, self.clickup, self.list_id = track, klaviyo, clickup, clickup_list_id
        self.state = state or FlowState()

    @staticmethod
    def task_tag(order_id: str) -> str:
        return "order-%s" % order_id

    # -- order shipped
    def order_shipped(self, shipment: Shipment) -> RunResult:
        st = self.state.get(shipment.order_id)
        result = RunResult(shipment.order_id)
        if st.get("klaviyo_sent") and not st.get("told_number"):  # a state kept before what was told was written beside it
            st["told_number"], st["told_email"], st["sends"] = st.get("tracking_number"), st.get("email"), 1
        corrected = st.get("tracking_number") not in (None, shipment.tracking_number)
        recarried = bool(st.get("problem")) and shipment.carrier != st.get("carrier")
        if corrected:  # a person fixed the number the vendor refused: register the new one from scratch
            for key in ("registered", "problem", "statuses_seen", "status_at"):
                st.pop(key, None)
        elif recarried:  # the carrier was what was missing
            st.pop("problem", None)
        st["tracking_number"], st["email"], st["carrier"] = shipment.tracking_number, shipment.email, shipment.carrier
        self._register(shipment, st, result)
        try:
            self._notify_customer(shipment, st, result)
        except Exception as exc:
            # the shop's own task does not wait for a customer event service that is down: the run still fails, so the event is tried again
            if _down(exc) and not st.get("task_id"):
                self._ensure_task(shipment, st, result)
                st["event_owed"] = True
                self.state.save()
            raise
        had_task = bool(st.get("task_id"))
        self._ensure_task(shipment, st, result)
        if st.get("event_owed") and result.klaviyo_sent:
            self.clickup.add_comment(st["task_id"], "Customer event sent.")
            del st["event_owed"]
        if (corrected or recarried) and had_task:
            self.clickup.update_task(st["task_id"], name=self._task_name(shipment, result.problem))
            self.clickup.add_comment(st["task_id"], "Tracking number corrected to %s." % shipment.tracking_number if corrected else "Carrier code set to %s." % shipment.carrier)
        self.state.save()
        return result

    def _register(self, s: Shipment, st: dict[str, Any], result: RunResult) -> None:
        if st.get("registered") or st.get("problem"):
            result.registered, result.problem = bool(st.get("registered")), st.get("problem")
            return
        entry: dict[str, Any] = {"number": s.tracking_number, "tag": s.order_id, "order_no": s.order_id if 5 <= len(s.order_id) <= 50 else None}
        entry = {k: v for k, v in entry.items() if v is not None}
        if s.carrier is not None:
            entry["carrier"] = s.carrier
        reg = self.track.register([entry])
        if s.tracking_number in reg.usable:
            st["registered"] = True
            result.registered = True
            return
        rejected = [r for r in reg.rejected if r["number"] == s.tracking_number]
        reason = rejected[0] if rejected else {"class": track17.OTHER, "message": "17TRACK answered neither accepted nor rejected"}
        if reason["class"] in FIXABLE:
            st["problem"] = "%s: %s" % (reason["class"], reason["message"])
            result.problem = st["problem"]
            return
        # A transient or unclassified rejection is not for a person to fix: stop here so a later run tries again.
        raise RuntimeError("17TRACK did not register %s (%s: %s)" % (s.tracking_number, reason["class"], reason["message"]))

    def _notify_customer(self, s: Shipment, st: dict[str, Any], result: RunResult) -> None:
        if st.get("klaviyo_sent") and st.get("told_number") == s.tracking_number and (not s.email or st.get("told_email") == s.email):
            result.klaviyo_sent = True
            return
        if st.get("problem"):
            result.skipped.append("klaviyo: tracking problem, the customer is not sent a bad number")
            return
        if self.klaviyo is None:
            result.skipped.append("klaviyo: not connected")
            return
        if not s.email:
            result.skipped.append("klaviyo: no email on the order")
            return
        sends = st.get("sends", 0)
        self.klaviyo.track_event("Order Shipped", {"email": s.email}, properties={"order_id": s.order_id, "tracking_number": s.tracking_number, "carrier": s.carrier, "items": s.items},
                                 value=s.value, value_currency=s.currency, time_iso=s.shipped_at_iso,
                                 unique_id="shipped:%s:%d" % (s.order_id, sends) if sends else "shipped:%s" % s.order_id)
        st["klaviyo_sent"], st["told_number"], st["told_email"], st["sends"] = True, s.tracking_number, s.email, sends + 1
        result.klaviyo_sent = True

    def _ensure_task(self, s: Shipment, st: dict[str, Any], result: RunResult) -> None:
        if st.get("task_id"):
            result.task_id = st["task_id"]
            return
        if st.get("problem"):
            extra = {"priority": HIGH, "description": "17TRACK refused %s. %s" % (s.tracking_number, st["problem"])}
        else:
            extra = {"description": "Registered with 17TRACK. Customer event sent: %s." % ("yes" if st.get("klaviyo_sent") else "no")}
        task, created = self.clickup.ensure_task(self.list_id, self.task_tag(s.order_id), self._task_name(s, st.get("problem")), **extra)
        st["task_id"] = str(task["id"])
        result.task_id, result.task_created = st["task_id"], created

    @staticmethod
    def _task_name(s: Shipment, problem: str | None) -> str:
        return "Fix tracking for order %s" % s.order_id if problem else "Order %s shipped, tracking %s" % (s.order_id, s.tracking_number)

    # -- a status push
    def order_for(self, tag: str | None, number: str) -> str | None:
        if tag and tag in self.state.orders:
            return tag
        return next((oid for oid, st in self.state.orders.items() if st.get("tracking_number") == number), None)

    def on_tracking_event(self, event: Mapping[str, Any]) -> str:
        """Act on a parsed notification (`track17.parse_event`). Returns what was done: delivered, problem, stopped, ignored, late (a problem told after newer news), unknown_order, stale or duplicate."""
        order_id = self.order_for(event.get("tag"), event["number"])
        if order_id is None:
            return "unknown_order"
        st = self.state.get(order_id)
        status = event.get("status") or ("Stopped" if event["event"] == "TRACKING_STOPPED" else None)
        seen = st.setdefault("statuses_seen", [])
        at = event.get("at")  # the carrier's time for its newest event, UTC, so a second missed delivery is not taken for the first one sent again
        state = "%s/%s" % (status, event.get("sub_status"))
        marker = "%s@%s" % (state, at) if at else state
        told = [m.split("@")[0] for m in seen]
        if status == "Delivered":
            repeat = any(m.startswith("Delivered/") for m in told)  # a parcel arrives once, whatever the carrier adds afterwards
        elif at:
            repeat = marker in seen
        else:
            repeat = told[-1:] == [state]  # without a time only the last push sent again is a repeat: the same news after other news is new
        if repeat:
            return "duplicate"
        late = bool(at) and at < st.get("status_at", "")
        # older news does not take the parcel back, but a missed delivery or an arrival nobody was told of (its first push failed here) is still told
        if late and status not in ("Delivered", *PROBLEM_STATUSES):
            return "stale"
        if status != "Delivered" and any(m.startswith("Delivered/") for m in seen):
            return "stale"  # a retry of an older push: nothing changes about a parcel after it arrived
        outcome = "ignored"
        task_id = st.get("task_id")
        if status == "Delivered":
            email = st.get("email")
            if email and self.klaviyo is not None and not st.get("delivered_sent"):
                self.klaviyo.track_event("Order Delivered", {"email": email}, properties={"order_id": order_id, "tracking_number": event["number"]}, unique_id="delivered:%s" % order_id)
                st["delivered_sent"] = True
            if task_id:
                self.clickup.add_comment(task_id, "Delivered (%s)." % event.get("sub_status"))
                closed = self.clickup.closed_status(self.list_id)
                if closed:
                    self.clickup.update_task(task_id, status=closed)
            outcome = "delivered"
        elif status in PROBLEM_STATUSES:
            if task_id:
                self.clickup.add_comment(task_id, "%s: %s" % (status, event.get("sub_status")))
                self.clickup.update_task(task_id, priority=URGENT)
            outcome = "problem"
        elif status == "Stopped":
            if task_id:
                self.clickup.add_comment(task_id, "17TRACK stopped tracking this number.")
            outcome = "stopped"
        seen.append(marker)  # recorded only after every call above went through, so a failure is pushed again
        if late and status != "Delivered":
            outcome = "late"  # told now, and the newer news stays as the parcel's status
        elif at:
            st["status_at"] = max(at, st.get("status_at", ""))
        self.state.save()
        return outcome
