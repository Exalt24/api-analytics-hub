"""What the receiver does with an Asana event: keep the ticket ledger in step with what people do to the tickets in Asana.

A webhook event is compact: it names the resource and the action and nothing else ("We expect integrations to make additional requests to the API to retrieve the latest state"). So for a
`task` event on a ticket this flow made, the handler asks Asana for the task and copies the one fact the flow needs, whether it is completed:

  * completed in Asana        -> the ledger marks the ticket `closed`, so the same failure coming back REOPENS it (app/orchestration/failure_ticket.py);
  * reopened in Asana         -> `open`;
  * deleted in Asana          -> the ledger forgets it, so the next failure makes a new ticket.

An event for a task this ledger has no ticket for is ignored (the webhook may watch a whole project, which holds other people's tasks), and every other resource type is ignored too.
"""
from __future__ import annotations

from typing import Any

from .errors import ApiError
from .ledger import Ledger


class TicketResolutionHandler:
    def __init__(self, ledger: Ledger, client: Any, sink_name: str = "asana"):
        self.ledger, self.client, self.sink_name = ledger, client, sink_name

    def __call__(self, event: dict[str, Any]) -> None:
        resource = event.get("resource") or {}
        if resource.get("resource_type") != "task" or event.get("action") not in ("changed", "deleted"):
            return
        row = self.ledger.ticket_by_ref(self.sink_name, str(resource.get("gid", "")))
        if row is None:
            return
        fp = row["fingerprint"]
        if event["action"] == "deleted":
            self.ledger.forget_ticket(fp)
            self.ledger.audit("handler", "ticket_deleted_in_asana", fp)
            return
        try:
            task = self.client.get_task(row["ref"], "completed")
        except ApiError as exc:
            if exc.status == 404:
                self.ledger.forget_ticket(fp)
                self.ledger.audit("handler", "ticket_gone_in_asana", fp)
                return
            raise
        state = "closed" if task.get("completed") else "open"
        if state != row["state"]:
            self.ledger.set_ticket_state(fp, state)
            self.ledger.audit("handler", "ticket_%s_in_asana" % state, fp)
