"""Order shipped -> 17TRACK register -> Klaviyo event -> ClickUp task, against the three stand-in servers, and the status pushes that come back over real HTTP.

What is pinned here, each by a test a guard in tests/mutation_check_commerce_tools.py breaks the code under:
  * one run does all three steps and a second run of the same order does nothing new (no second event, no second task, no second registration);
  * a run that dies half way is simply run again and finishes only what is missing;
  * a number 17TRACK refuses for a reason a person must fix is not mailed to the customer: no Klaviyo event, and a ClickUp task that says what to fix; a corrected number starts again;
  * a Delivered push records one Klaviyo event and completes the task, an exception raises the priority, the same push twice does nothing, a push for an order nobody knows is ignored;
  * seeded random worlds: with faults on all three servers and a caller that retries, every good order ends with one registration, one customer event and one task, every bad order with one task and
    no customer event.
"""
from __future__ import annotations

import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.clickup_fake import TOKEN as CU_TOKEN, FakeClickUp  # noqa: E402
from app.connectors.fake_http import Fault  # noqa: E402
from app.connectors.klaviyo_fake import API_KEY, FakeKlaviyo  # noqa: E402
from app.connectors.track17_fake import KEY, Fake17Track  # noqa: E402
from app.orchestration import track17  # noqa: E402
from app.orchestration.clickup import ClickUpClient  # noqa: E402
from app.orchestration.errors import OrchestrationError  # noqa: E402
from app.orchestration.klaviyo import KlaviyoClient  # noqa: E402
from app.orchestration.ship_flow import FlowState, Shipment, ShipFlow  # noqa: E402
from app.orchestration.track17 import Track17Client, Track17Webhook  # noqa: E402
from app.orchestration.webhook import serve  # noqa: E402


class World:
    def __init__(self, stack, **kw):
        self.kl, self.cu, self.tr = stack
        self.cu.add_list("901")
        no_sleep = lambda s: None  # noqa: E731
        self.flow = ShipFlow(Track17Client(KEY, self.tr.base, sleep=no_sleep, **kw), KlaviyoClient(API_KEY, self.kl.url, sleep=no_sleep, **kw),
                             ClickUpClient(CU_TOKEN, self.cu.url, sleep=no_sleep, **kw), clickup_list_id="901")

    def shipped_events(self, metric="Order Shipped"):
        return [e for e in self.kl.events if e["metric"] == metric]

    def tasks(self):
        return list(self.cu.tasks.values())


@pytest.fixture
def world():
    with FakeKlaviyo() as kl, FakeClickUp() as cu, Fake17Track() as tr:
        yield World((kl, cu, tr))


def order(oid="A1001", number="RR123456789CN", **kw):
    return Shipment(oid, number, email=kw.pop("email", "sarah@example.com"), value=49.5, currency="USD", items=["Mug"], shipped_at_iso="2026-12-10T08:00:00+00:00", **kw)


def test_one_run_registers_tells_the_customer_and_opens_a_task(world):
    result = world.flow.order_shipped(order())
    assert result.registered and result.klaviyo_sent and result.task_created and result.problem is None
    assert world.tr.registered["RR123456789CN"]["tag"] == "A1001"
    (event,) = world.shipped_events()
    assert event["unique_id"] == "shipped:A1001" and event["properties"]["tracking_number"] == "RR123456789CN" and event["value"] == 49.5
    (task,) = world.tasks()
    assert task["name"] == "Order A1001 shipped, tracking RR123456789CN" and {t["name"] for t in task["tags"]} == {"order-A1001"}


def test_a_second_run_of_the_same_order_does_nothing_new(world):
    world.flow.order_shipped(order())
    sent, asked = [len(world.kl.requests), len(world.tr.requests)], len(world.cu.requests)
    again = world.flow.order_shipped(order())
    assert again.task_id and not again.task_created and again.klaviyo_sent
    assert [len(world.kl.requests), len(world.tr.requests)] == sent
    assert [r.method for r in world.cu.requests[asked:]] == ["GET"]  # it only looks that the task is still there
    assert len(world.shipped_events()) == 1 and len(world.tasks()) == 1


def test_a_state_that_is_lost_still_does_not_double_anything_because_each_service_guards_itself(world):
    world.flow.order_shipped(order())
    world.flow.state = FlowState()  # the local file is gone
    again = world.flow.order_shipped(order())
    assert again.registered and again.klaviyo_sent and not again.task_created
    assert len(world.shipped_events()) == 1 and len(world.tasks()) == 1 and len(world.tr.registered) == 1


def test_a_run_that_stops_after_the_registration_is_finished_by_the_next_run(world):
    world.kl.faults.extend([Fault(401, {"errors": [{"detail": "revoked"}]})])
    with pytest.raises(OrchestrationError):
        world.flow.order_shipped(order())
    assert world.flow.state.get("A1001")["registered"] is True and not world.flow.state.get("A1001").get("klaviyo_sent")
    assert world.tasks() == [] and len(world.tr.requests) == 1
    result = world.flow.order_shipped(order())
    assert result.klaviyo_sent and result.task_created and len(world.tr.requests) == 1  # the registration was not repeated
    assert len(world.shipped_events()) == 1 and len(world.tasks()) == 1


def test_a_number_the_vendor_refuses_is_not_mailed_and_opens_a_task_that_says_what_to_fix(world):
    result = world.flow.order_shipped(order("B2002", "1234"))
    assert result.problem.startswith(track17.INVALID) and not result.klaviyo_sent and result.task_created
    assert world.shipped_events() == [] and any("no email" not in s for s in result.skipped)
    (task,) = world.tasks()
    assert task["name"] == "Fix tracking for order B2002" and task["priority"] == 2 and "1234" in task["description"]


def test_a_carrier_that_cannot_be_detected_is_a_problem_for_a_person_and_a_corrected_number_starts_again(world):
    first = world.flow.order_shipped(order("C3003", "ABC12345XYZ"))
    assert first.problem.startswith(track17.NEEDS_CARRIER)
    fixed = world.flow.order_shipped(order("C3003", "RR999999999CN"))
    assert fixed.problem is None and fixed.registered and fixed.klaviyo_sent and not fixed.task_created
    (task,) = world.tasks()
    assert task["name"] == "Order C3003 shipped, tracking RR999999999CN"
    assert [c["text"] for c in world.cu.comments[task["id"]]] == ["Tracking number corrected to RR999999999CN."]
    assert len(world.shipped_events()) == 1


def test_an_order_with_no_email_is_registered_and_tracked_but_nothing_is_sent_to_klaviyo(world):
    result = world.flow.order_shipped(Shipment("D4004", "RR555555555CN"))
    assert result.registered and not result.klaviyo_sent and any("no email" in s for s in result.skipped) and world.kl.events == []


def test_a_transient_rejection_stops_the_run_so_a_later_one_tries_again_and_makes_no_task_yet(world):
    world.tr.faults.append(Fault(200, {"code": 0, "data": {"accepted": [], "rejected": [{"number": "RR123456789CN", "error": {"code": -18010003, "message": "Internal service error."}}]}}))
    with pytest.raises(RuntimeError):
        world.flow.order_shipped(order())
    assert world.tasks() == [] and world.kl.events == []
    assert world.flow.order_shipped(order()).task_created


def test_the_state_file_survives_a_restart(tmp_path):
    path = tmp_path / "flow.json"
    s1 = FlowState(path)
    s1.get("A1")["registered"] = True
    s1.save()
    assert FlowState(path).get("A1") == {"registered": True}


# -- the status pushes

def push_events(world, handler_target):
    """A real HTTP receiver for the 17TRACK pushes, wired to the flow's handler. Returns (server, stop)."""
    rx = Track17Webhook(KEY, handler_target)
    http_server = serve(rx, "127.0.0.1", 0, prefix="17track")
    threading.Thread(target=http_server.serve_forever, daemon=True).start()
    world.tr.webhook_url = "http://127.0.0.1:%d/hooks/17track/17track" % http_server.server_address[1]

    def stop():
        http_server.shutdown()
        http_server.server_close()

    return rx, stop


def test_a_list_that_names_its_own_statuses_has_its_task_moved_to_the_closed_one(world):
    """A ClickUp list closes with whatever it calls that status; asking such a list for "complete" is refused and the delivery was never recorded."""
    world.cu.statuses["901"] = [("planned", "open"), ("rolled back", "done"), ("released", "closed")]
    world.flow.order_shipped(order())
    rx, stop = push_events(world, lambda ev: world.flow.on_tracking_event(ev))
    try:
        world.tr.set_status("RR123456789CN", "Delivered", "Delivered_Other")
        assert world.tr.push("RR123456789CN") == 200
        assert [t["status"] for t in world.tasks()] == [{"status": "released"}]
    finally:
        stop()


def test_a_delivered_push_over_real_http_records_one_event_completes_the_task_and_a_repeat_does_nothing(world):
    world.flow.order_shipped(order())
    rx, stop = push_events(world, lambda ev: world.flow.on_tracking_event(ev))
    try:
        world.tr.set_status("RR123456789CN", "Delivered", "Delivered_Other")
        assert world.tr.push("RR123456789CN") == 200 and world.tr.push("RR123456789CN") == 200
        (task,) = world.tasks()
        assert task["status"] == {"status": "complete"} and [c["text"] for c in world.cu.comments[task["id"]]] == ["Delivered (Delivered_Other)."]
        assert [e["unique_id"] for e in world.shipped_events("Order Delivered")] == ["delivered:A1001"]
        # the same status again as a NEW push body (a different sub status) does not mail the customer twice
        world.tr.set_status("RR123456789CN", "Delivered", "Delivered_Again")
        assert world.tr.push("RR123456789CN") == 200
        assert len(world.shipped_events("Order Delivered")) == 1
        assert len([r for r in world.kl.requests if b"Order Delivered" in r.body]) == 1  # not sent a second time and dropped by the vendor: not sent
    finally:
        stop()


def test_an_exception_raises_the_priority_once_per_status_and_a_stopped_tracking_comments(world):
    world.flow.order_shipped(order())
    flow = world.flow
    parsed = lambda status, sub=None, event="TRACKING_UPDATED": {"event": event, "number": "RR123456789CN", "carrier": 3011, "tag": "A1001", "status": status, "sub_status": sub}  # noqa: E731
    assert flow.on_tracking_event(parsed("InTransit", "InTransit_Other")) == "ignored"
    assert flow.on_tracking_event(parsed("Exception", "Exception_Returning")) == "problem"
    assert flow.on_tracking_event(parsed("Exception", "Exception_Returning")) == "duplicate"
    assert flow.on_tracking_event(parsed(None, None, "TRACKING_STOPPED")) == "stopped"
    (task,) = world.tasks()
    assert task["priority"] == 1
    assert [c["text"] for c in world.cu.comments[task["id"]]] == ["Exception: Exception_Returning", "17TRACK stopped tracking this number."]


def test_a_push_for_an_order_nobody_knows_is_ignored_and_a_tag_is_not_needed_to_find_the_order(world):
    world.flow.order_shipped(order())
    assert world.flow.on_tracking_event({"event": "TRACKING_UPDATED", "number": "ZZ00000000", "tag": "nope", "status": "Delivered", "sub_status": "x"}) == "unknown_order"
    assert world.flow.on_tracking_event({"event": "TRACKING_UPDATED", "number": "RR123456789CN", "tag": None, "status": "Delivered", "sub_status": "x"}) == "delivered"


def test_a_failing_downstream_call_is_not_marked_handled_so_the_next_push_does_the_work(world):
    world.flow.order_shipped(order())
    ev = {"event": "TRACKING_UPDATED", "number": "RR123456789CN", "tag": "A1001", "status": "Delivered", "sub_status": "x"}
    world.cu.faults.append(Fault(401, {"err": "Token invalid", "ECODE": "OAUTH_025"}))
    with pytest.raises(OrchestrationError):
        world.flow.on_tracking_event(ev)
    assert world.flow.on_tracking_event(ev) == "delivered"
    assert len(world.shipped_events("Order Delivered")) == 1


# -- random worlds

def test_seeded_random_worlds_end_with_one_registration_one_event_and_one_task_per_good_order():
    good_numbers = ["RR%09dCN" % i for i in range(1, 9)]
    for seed in range(25):
        rng = random.Random(seed)
        with FakeKlaviyo() as kl, FakeClickUp() as cu, Fake17Track() as tr:
            world = World((kl, cu, tr), max_retries=3)
            orders: list[Shipment] = []
            for i in range(rng.randint(2, 6)):
                bad = rng.random() < 0.3
                number = rng.choice(["1234", "ABC12345XYZ"]) if bad else good_numbers[i]
                orders.append(Shipment("O%d" % (100 + i), number, email=None if rng.random() < 0.15 else "c%d@example.com" % i, items=["x"]))
            for _ in range(rng.randint(0, 14)):
                target = rng.choice([kl, cu, tr])
                roll = rng.random()
                target.faults.append(Fault(rng.choice([500, 503]), {"errors": [{"detail": "down"}], "err": "down", "code": 503}) if roll < 0.5 else Fault(0, drop=True))
            kl.lose_answers, cu.lose_answers, tr.lose_answers = rng.randint(0, 1), rng.randint(0, 1), rng.randint(0, 1)
            for o in orders:
                for _attempt in range(8):
                    try:
                        world.flow.order_shipped(o)
                        break
                    except Exception:  # noqa: BLE001 - the caller of a flow retries a failed run
                        continue
                else:
                    pytest.fail("an order never finished (seed %d)" % seed)
            for o in orders:
                bad = o.tracking_number in ("1234", "ABC12345XYZ")
                tag = "order-%s" % o.order_id
                tasks = [t for t in cu.tasks.values() if tag in [x["name"] for x in t["tags"]]]
                events = [e for e in kl.events if e["properties"].get("order_id") == o.order_id and e["metric"] == "Order Shipped"]
                assert len(tasks) == 1, "order %s has %d tasks (seed %d)" % (o.order_id, len(tasks), seed)
                if bad:
                    assert events == [] and o.tracking_number not in tr.registered and tasks[0]["name"].startswith("Fix tracking")
                else:
                    assert o.tracking_number in tr.registered and tr.registered[o.tracking_number]["tag"] == o.order_id
                    assert len(events) == (1 if o.email else 0), "order %s has %d events (seed %d)" % (o.order_id, len(events), seed)
            assert len(tr.registered) == sum(1 for o in orders if o.tracking_number in good_numbers)


def test_a_second_missed_delivery_after_other_news_is_told_again_and_the_same_push_is_not(world):
    world.flow.order_shipped(order())
    seen = []
    rx, stop = push_events(world, lambda ev: seen.append(world.flow.on_tracking_event(ev)))
    try:
        for status, sub in (("InTransit", "InTransit_Other"), ("DeliveryFailure", "DeliveryFailure_NoBody"), ("InTransit", "InTransit_PickedUp"), ("DeliveryFailure", "DeliveryFailure_NoBody")):
            world.tr.set_status("RR123456789CN", status, sub)
            assert world.tr.push("RR123456789CN") == 200
        rx.handled.clear()  # the API builds a receiver for every delivery, so there the flow is what has to drop a repeat
        assert world.tr.push("RR123456789CN") == 200  # 17TRACK sending the last one again
        assert seen == ["ignored", "problem", "ignored", "problem", "duplicate"]
        (task,) = world.tasks()
        assert [c["text"] for c in world.cu.comments[task["id"]]].count("DeliveryFailure: DeliveryFailure_NoBody") == 2
    finally:
        stop()


def test_an_older_push_that_arrives_late_does_not_take_the_parcel_back(world):
    world.flow.order_shipped(order())
    push = lambda status, at: world.flow.on_tracking_event({"event": "TRACKING_UPDATED", "number": "RR123456789CN", "status": status, "sub_status": status, "at": at})
    assert push("DeliveryFailure", "2026-03-02T10:00:00Z") == "problem"
    assert push("InTransit", "2026-03-01T10:00:00Z") == "stale"


def test_two_missed_deliveries_in_a_row_are_both_told_and_an_arrival_is_told_once(world):
    world.flow.order_shipped(order())
    push = lambda status, at: world.flow.on_tracking_event({"event": "TRACKING_UPDATED", "number": "RR123456789CN", "status": status, "sub_status": status, "at": at})
    assert push("DeliveryFailure", "2026-03-01T10:00:00Z") == "problem"
    assert push("DeliveryFailure", "2026-03-02T10:00:00Z") == "problem"
    assert push("Delivered", "2026-03-03T10:00:00Z") == "delivered"
    assert push("Delivered", "2026-03-04T10:00:00Z") == "duplicate"  # the carrier added a line after it arrived
    (task,) = world.tasks()
    assert [c["text"] for c in world.cu.comments[task["id"]]] == ["DeliveryFailure: DeliveryFailure"] * 2 + ["Delivered (Delivered)."]


def test_news_without_a_carrier_time_is_a_repeat_only_when_it_is_the_last_one(world):
    world.flow.order_shipped(order())
    push = lambda status: world.flow.on_tracking_event({"event": "TRACKING_UPDATED", "number": "RR123456789CN", "status": status, "sub_status": status})
    assert [push(s) for s in ("DeliveryFailure", "DeliveryFailure", "InTransit", "DeliveryFailure")] == ["problem", "duplicate", "ignored", "problem"]


@pytest.mark.parametrize("timed", [True, False], ids=["with the carrier's times", "without times"])
def test_seeded_tracking_histories_tell_every_missed_delivery_once(world, timed):
    """Carrier news in order, mixed with 17TRACK sending old pushes again and a task tool that is down for a call: a failure is told once each time the
    carrier reports it, however often it is pushed and whatever arrived in between, and an arrival is told once. Without times two reports that read alike
    cannot be told apart, so there only the last push is ever sent again."""
    for seed in range(20):
        rng = random.Random(seed)
        number, oid = "RR%09dCN" % seed, "H%d" % seed
        world.flow.order_shipped(order(oid, number))
        task_id = world.flow.state.get(oid)["task_id"]
        history = []
        for i in range(rng.randint(2, 8)):
            status = rng.choice(["InTransit", "DeliveryFailure", "DeliveryFailure", "Exception", "Delivered"])
            event = {"event": "TRACKING_UPDATED", "number": number, "tag": oid, "status": status, "sub_status": status + "_" + rng.choice("ab")}
            if not timed and history and (history[-1]["status"], history[-1]["sub_status"]) == (event["status"], event["sub_status"]):
                continue
            if timed:
                event["at"] = "2026-03-%02dT10:00:00Z" % (i + 1)
            history.append(event)
        pushes, failed = [], []
        for i, event in enumerate(history):
            down = rng.random() < 0.2
            pushes.append((event, down))
            if down:
                failed.append(event)
            if timed and i and rng.random() < 0.4:
                pushes.append((rng.choice(history[: i + 1]), False))
            elif not timed and rng.random() < 0.4:
                pushes.append((event, False))
        pushes += [(event, False) for event in failed] if timed else []
        told, arrived = [], False
        for event, down in pushes:
            if down:
                world.cu.faults.append(Fault(401, {"err": "Token invalid", "ECODE": "OAUTH_025"}))
                try:
                    world.flow.on_tracking_event(event)
                except OrchestrationError:
                    if not timed:  # 17TRACK pushes it again before anything newer
                        world.flow.on_tracking_event(event)
                        down = False
                world.cu.faults.clear()
                if down:
                    continue
            else:
                world.flow.on_tracking_event(event)
            if not arrived and event["status"] in ("DeliveryFailure", "Exception") and (not timed or event not in told):
                if timed or not told or told[-1] is not event:
                    told.append(event)
            arrived = arrived or event["status"] == "Delivered"
        texts = [c["text"] for c in world.cu.comments.get(task_id, [])]
        problems = sorted(t for t in texts if not t.startswith("Delivered"))
        assert problems == sorted("%s: %s" % (e["status"], e["sub_status"]) for e in told), "seed %d: %r" % (seed, [(e["status"], e.get("at"), d) for e, d in pushes])
        assert len([t for t in texts if t.startswith("Delivered")]) == (1 if arrived else 0), "seed %d" % seed


def test_an_arrival_whose_task_comment_failed_is_not_sent_to_the_customer_again(world):
    world.flow.order_shipped(order())
    ev = {"event": "TRACKING_UPDATED", "number": "RR123456789CN", "tag": "A1001", "status": "Delivered", "sub_status": "x"}
    world.cu.faults.append(Fault(401, {"err": "Token invalid", "ECODE": "OAUTH_025"}))
    with pytest.raises(OrchestrationError):
        world.flow.on_tracking_event(ev)
    world.cu.faults.clear()
    assert world.flow.on_tracking_event(ev) == "delivered"
    assert len([r for r in world.kl.requests if b"Order Delivered" in r.body]) == 1  # the push sent again finishes the task and mails nothing


def test_a_shop_without_clickup_is_still_tracked_and_its_customer_still_told(world):
    flow = ShipFlow(world.flow.track, world.flow.klaviyo, None, state=world.flow.state)
    done = flow.order_shipped(order())
    assert done.registered and done.klaviyo_sent and done.task_id is None and not done.task_created
    again = flow.order_shipped(order(number="RR999999999CN"))  # a corrected number has no task to rename
    assert again.registered and again.task_id is None
    push = {"event": "TRACKING_UPDATED", "tag": "A1001", "number": "RR999999999CN"}
    assert flow.on_tracking_event({**push, "status": "Exception", "sub_status": "Exception_Other"}) == "problem"
    assert flow.on_tracking_event({**push, "status": "Delivered", "sub_status": "Delivered_Other"}) == "delivered"
    assert flow.on_tracking_event({**push, "event": "TRACKING_STOPPED", "status": None, "sub_status": None}) == "stale"


def _answers_lost(monkeypatch, klaviyo):
    """Klaviyo takes the request and the answer never comes back."""
    real, losing = klaviyo._handle, [True]
    monkeypatch.setattr(klaviyo, "_handle", lambda seen: (lambda got: (*got[:3], got[3] or losing[0]))(real(seen)))
    return losing


def test_a_number_corrected_after_a_lost_answer_is_told_as_a_new_event(world, monkeypatch):
    losing = _answers_lost(monkeypatch, world.kl)
    with pytest.raises(OrchestrationError):
        world.flow.order_shipped(order(number="RR111111111CN"))
    losing[0] = False
    result = world.flow.order_shipped(order(number="RR222222222CN"))
    assert result.klaviyo_sent
    assert [(e["unique_id"], e["properties"]["tracking_number"]) for e in world.shipped_events()] == [
        ("shipped:A1001", "RR111111111CN"), ("shipped:A1001:1", "RR222222222CN")]


def test_the_same_number_tried_again_after_a_lost_answer_is_the_same_event(world, monkeypatch):
    losing = _answers_lost(monkeypatch, world.kl)
    with pytest.raises(OrchestrationError):
        world.flow.order_shipped(order())
    losing[0] = False
    assert world.flow.order_shipped(order()).klaviyo_sent
    assert [e["unique_id"] for e in world.shipped_events()] == ["shipped:A1001"]


def test_an_arrival_told_under_a_lost_answer_does_not_swallow_the_corrected_number(world, monkeypatch):
    losing = _answers_lost(monkeypatch, world.kl)
    st = {"email": "sarah@example.com"}
    with pytest.raises(OrchestrationError):
        world.flow._tell_delivered("A1001", "RR111111111CN", st)
    losing[0] = False
    world.flow._tell_delivered("A1001", "RR222222222CN", st)
    assert [e["unique_id"] for e in world.shipped_events("Order Delivered")] == ["delivered:A1001", "delivered:A1001:1"]


@pytest.mark.parametrize("status, sub", [("Exception", "Exception_Returned"), ("Delivered", "Delivered_Other")])
def test_a_push_that_failed_half_way_writes_its_comment_once(world, monkeypatch, status, sub):
    world.flow.order_shipped(order())
    push = {"event": "TRACKING_UPDATED", "number": "RR123456789CN", "tag": "A1001", "status": status, "sub_status": sub}
    real, failed = world.flow.clickup.update_task, []

    def down_once(*args, **kw):
        if not failed:
            failed.append(True)
            raise RuntimeError("ClickUp answered 503")
        return real(*args, **kw)

    monkeypatch.setattr(world.flow.clickup, "update_task", down_once)
    with pytest.raises(RuntimeError):
        world.flow.on_tracking_event(push)
    world.flow.on_tracking_event(push)
    (task,) = world.tasks()
    assert len(world.cu.comments[task["id"]]) == 1
