---
name: msp-desk
description: Triage the open help desk tickets with the msp tools (HaloPSA tickets, Hudu records, Yeastar extensions and calls), for a callback list or a priority change.
---

# Help desk triage

1. Call `msp__open_tickets` once. It returns each open ticket with the client's Hudu assets and articles, the caller's extension, their last call and `gaps`.
2. For a callback list, give one line per ticket: ticket id, client, what is wrong, who to ring, their extension, their last call (time, disposition), and the Hudu asset or article that helps.
3. Never invent an extension, a phone number or a record. Where `gaps` says something could not be matched, say that instead.
4. A ticket that says phones or calls are failing for a whole client is priority 2. Change a priority only with `msp__set_ticket_priority`, and only when asked.
5. Say which tickets you changed and from what priority to what.
