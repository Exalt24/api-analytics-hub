"""What the failure review of 2026-12-31 found: a disconnected store said wrongly in the monthly email, a plain refusal read as a maybe, a double press that
locked an order, and a report marked as possibly sent before the mail server had it."""
from __future__ import annotations

import asyncio
import os
import socket
import threading
from datetime import date
from email.message import EmailMessage

import pytest

from app.fulfillment import service
from app.fulfillment.errors import OrderStateError
from app.report.schedule import smtp_sender
from test_fulfillment_db import new_order, with_fulfilment
from test_fulfillment_db import world as fulfilment_world  # noqa: F401
from test_live_use_db import account, add_key, add_store, admin_rows, call, client, mail_job, needs_db, short_report, world  # noqa: F401
from test_outside_faults_db import apply, new_campaign, plan, winning_sets
from test_outside_faults_db import world as ads_world  # noqa: F401

pytestmark = needs_db

READ = ("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
        "values (%s, %s, 'manual', '2026-10-01', %s, 'succeeded', %s) returning 1")


def words(message: EmailMessage) -> str:
    return " ".join(message.get_body().get_content().split())


def page(client, key) -> dict:
    return call(client, "get", "/api/reports/schedule", key).json()


def two_stores(name: str):
    admin_rows("delete from report_schedule")
    tenant, key = account(name)
    main = add_store(tenant, "m-%s.myshopify.com" % tenant[:6], "Main shop")
    pop = add_store(tenant, "p-%s.myshopify.com" % tenant[:6], "Pop-up store")
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'x@example.com', 3)", (tenant,))
    return tenant, key, main, pop


def disconnect(connection_id) -> None:
    admin_rows("update platform_connection set status = 'revoked' where id = %s returning 1", (connection_id,))


def test_a_disconnected_store_that_was_read_to_the_end_does_not_make_the_report_short(client, world):
    tenant, key, main, pop = two_stores("closed")
    for cid in (main, pop):
        admin_rows(READ, (tenant, cid, "2026-10-31", "2026-11-01 09:00+00"))
    disconnect(pop)
    sent: list = []
    mail_job(sent.append, date(2026, 11, 3))
    got = page(client, key)
    assert "Pop-up store is disconnected. Its deck holds the sales saved for October 2026." in words(sent[0])
    assert got["problem"].startswith("The October 2026 report went out complete. Pop-up store is disconnected.")
    assert got["stale_month"] is None and "short" not in got["problem"]
    assert page(client, add_key(tenant, "viewer"))["problem"] == got["problem"]


def test_one_store_disconnected_in_the_middle_of_the_month_is_said_in_the_mail_and_on_the_page(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("left")
    store = add_store(tenant, "l-%s.myshopify.com" % tenant[:6], "Kape shop", month_rows=False)
    for month, days in ((9, range(1, 31)), (10, range(1, 10))):
        for day in days:
            for metric, value, currency in (("orders", 10, None), ("gross_sales", 1000, "EUR"), ("refunds", 0, "EUR"), ("net_sales", 1000, "EUR")):
                admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) values (%s, %s, %s, %s, %s, %s) returning 1",
                           (tenant, store, metric, date(2026, month, day), value, currency))
    admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
               "values (%s, %s, 'manual', '2026-09-01', '2026-10-10', 'succeeded', '2026-10-10 09:00+00') returning 1", (tenant, store))
    disconnect(store)
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'client@example.com', 1)", (tenant,))
    sent: list = []
    mail_job(sent.append, date(2026, 11, 2))
    assert "Kape shop is disconnected. Its sales are here to 9 October, so the October 2026 figures are missing days." in words(sent[0])
    got = page(client, key)
    assert "went out before everything was read" in got["problem"] and "Kape shop is disconnected, so the missing days were never read." in got["problem"]


def test_the_warning_about_a_short_report_stays_while_an_older_month_keeps_failing(client, world):
    tenant, key, store = short_report("oneday", "Kape shop")
    admin_rows("update report_schedule set updated_at = '2026-08-15' returning 1")
    mail_job(lambda message: None, date(2026, 11, 2))
    first = page(client, key)["problem"]
    mail_job(lambda message: None, date(2026, 11, 3))
    second = page(client, key)["problem"]
    for said in (first, second):
        assert "The August 2026 report did not go out" in said and "The October 2026 report went out." in said
    assert "2026-11-03" in second and second.count("The October 2026 report went out.") == 1
    admin_rows(READ, (tenant, store, "2026-10-31", "2026-11-05 09:00+00"))
    mail_job(lambda message: None, date(2026, 11, 6))
    assert page(client, key)["stale_month"] == "2026-10"


def test_every_month_that_could_not_go_out_is_said_not_only_the_oldest(client, world):
    tenant, key, store = short_report("threefail", "Kape shop")
    admin_rows("update report_schedule set updated_at = '2026-08-15' returning 1")

    def refuses(message):
        raise OSError("down")

    done = mail_job(refuses, date(2026, 11, 2))[tenant]
    said = page(client, key)["problem"]

    assert done.state == "failed"
    for month in ("August 2026", "September 2026", "October 2026"):
        assert month in said, said
    assert "the mail server could not be reached" in said, said
    assert said.count("The server tries again every day, for three months.") == 1


def test_the_corrected_deck_lists_the_stores_of_its_own_month(client, world):
    tenant, key, main, pop = two_stores("months")
    admin_rows(READ, (tenant, main, "2026-10-20", "2026-10-20 09:00+00"))
    admin_rows(READ, (tenant, pop, "2026-10-31", "2026-11-01 09:00+00"))
    disconnect(pop)
    mail_job(lambda message: None, date(2026, 11, 3))
    admin_rows(READ, (tenant, main, "2026-10-31", "2026-11-05 09:00+00"))
    got = page(client, key)
    assert got["stale_month"] == "2026-10" and [d["name"] for d in got["stale_decks"]] == ["Main shop", "Pop-up store"]
    for deck in got["stale_decks"]:
        assert call(client, "get", "/api/reports/monthly/2026-10/download?fresh=true&connection_id=%s" % deck["connection_id"], key).status_code == 200


def test_a_store_connected_since_does_not_ask_which_deck_of_an_older_month(client, world):
    admin_rows("delete from report_schedule")
    tenant, key = account("newer")
    add_store(tenant, "o-%s.myshopify.com" % tenant[:6], "Old shop")
    add_store(tenant, "n-%s.myshopify.com" % tenant[:6], "New shop", month_rows=False)
    assert call(client, "get", "/api/reports/monthly/2026-10/download?fresh=true", key).status_code == 200


def test_a_closed_store_with_only_zero_days_gets_no_deck(client, world):
    tenant, key = account("zeros")
    add_store(tenant, "m-%s.myshopify.com" % tenant[:6], "Main shop")
    pop = add_store(tenant, "p-%s.myshopify.com" % tenant[:6], "Pop-up store", month_rows=False)
    admin_rows("insert into metric_snapshot (tenant_id, connection_id, metric_key, observed_on, value_numeric, currency) "
               "values (%s, %s, 'net_sales', '2026-10-05', 0, 'EUR') returning 1", (tenant, pop))
    disconnect(pop)
    got = call(client, "get", "/api/reports/monthly/2026-10/stores", key)
    assert got.status_code == 200 and [d["name"] for d in got.json()["decks"]] == ["Main shop"]
    assert call(client, "get", "/api/reports/monthly/2026-13/stores", key).status_code == 400
    # and it holds back no comparison on the dashboard
    main = admin_rows("select id from platform_connection where tenant_id = %s and status <> 'revoked'", (tenant,))[0][0]
    for cid, end in ((pop, "2026-10-20"), (main, "2026-11-30")):
        admin_rows("insert into sync_run (tenant_id, connection_id, trigger, window_start, window_end, status, finished_at) "
                   "values (%s, %s, 'manual', '2026-09-01', %s, 'succeeded', %s) returning 1", (tenant, cid, end, "%s 09:00+00" % end))
    assert call(client, "get", "/api/kpis?month=2026-10", key).json()["disconnected"] == []


class Stopped(BaseException):
    """The job killed part way: nothing catches it."""


def test_a_job_stopped_before_the_message_is_handed_over_sends_it_next_time(client, world):
    admin_rows("delete from report_schedule")
    tenant, _ = account("hang")
    add_store(tenant, "h-%s.myshopify.com" % tenant[:6], "Kape shop")
    admin_rows("insert into report_schedule (tenant_id, email, day_of_month) values (%s, 'x@example.com', 1)", (tenant,))

    def killed_while_connecting(message, before_data=None):
        raise Stopped

    killed_while_connecting.tells_when_handing_over = True
    try:
        mail_job(killed_while_connecting, date(2026, 11, 2))
    except Stopped:
        pass
    sent: list = []
    assert mail_job(sent.append, date(2026, 11, 2))[tenant].state == "sent" and len(sent) == 1


# the ads world is skipped by its own module's mark, which does not travel with the fixture
@pytest.mark.skipif(not os.environ.get("ANALYTICS_TEST_DSN"), reason="ANALYTICS_TEST_DSN is not set")
def test_a_second_press_after_a_plain_refusal_says_the_same_again(ads_world):
    winning_sets(ads_world, new_campaign(ads_world, "Refused"), "Set R")
    made = plan(ads_world)
    ads_world.ads.deny_writes = True
    first, second = apply(ads_world, made), apply(ads_world, made)
    ads_world.ads.deny_writes = False
    assert first["problems"] == second["problems"] and "did not happen. Meta said:" in second["problems"][0]


def test_two_presses_of_send_that_are_both_refused_leave_the_order_cancellable(fulfilment_world):
    async def go(rig, partner, client, sleeps):
        partner.fail_posts = ["401", "401"]
        order = await new_order(rig, fulfilment_world)
        db = rig.acting(fulfilment_world.a, "clinic1")
        tenant = fulfilment_world.a.tenant
        got = await asyncio.gather(*(service.submit_order(db, client, tenant, order["id"], actor="clinic1") for _ in range(2)), return_exceptions=True)
        assert sorted(isinstance(g, OrderStateError) for g in got) == [False, True]
        assert (await service.cancel_order(db, tenant, order["id"], actor="clinic1"))["status"] == "cancelled"

    with_fulfilment(go)


def test_the_mail_sender_tells_the_moment_the_message_is_handed_over():
    said: list[str] = []
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def serve():
        conn, _ = listener.accept()
        lines = conn.makefile("rb")
        conn.sendall(b"220 hi\r\n")
        for line in iter(lines.readline, b""):
            verb = line[:4].upper().decode()
            said.append(verb)
            if verb == "DATA":
                conn.sendall(b"354 go\r\n")
                while lines.readline() not in (b".\r\n", b""):
                    pass
                conn.sendall(b"250 ok\r\n")
            elif verb == "QUIT":
                conn.sendall(b"221 bye\r\n")
                break
            else:
                conn.sendall(b"250 ok\r\n")
        conn.close()

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    send = smtp_sender({"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(listener.getsockname()[1]), "SMTP_FROM": "hub@example.com", "SMTP_SECURITY": "none"})
    message = EmailMessage()
    message["To"] = "x@example.com"
    message.set_content("report")
    send(message, lambda: said.append("MARKED"))
    server.join(10)
    listener.close()
    assert send.tells_when_handing_over and said.index("RCPT") < said.index("MARKED") < said.index("DATA")
