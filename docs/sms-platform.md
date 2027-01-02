---
type: reference
updated: 2026-12-14
---
*A multi-tenant SMS platform inside the hub: register who sends, record who agreed, queue a text, send it over SMPP, read the receipts and obey STOP. Tested against a stand-in SMSC.*

## Read this first

The SMPP client is written from the SMPP 3.4 specification (issue 1.2, smpp.org) and tested against a stand-in SMSC in `tests/smsc_stand_in.py` that speaks the same PDUs; the 10DLC rules are written from Twilio's A2P 10DLC pages. Connecting a carrier or aggregator is setting `SMPP_HOST`, `SMPP_PORT`, `SMPP_SYSTEM_ID` and `SMPP_PASSWORD` (and `SMPP2_*` for a second link), then sending one message to a number you own and reading the receipt back.

The dashboard's Texting page and `app/api/sms.py` are the way in; `app/smsgate/service.py` keeps the outbox in Postgres and sends it. `app/sms.py` (the Twilio REST sender) and `app/messaging_inbound.py` serve the appointment confirmation flow separately.

## The four parts

| File | What it does |
|---|---|
| `app/smsgate/segments.py` | The GSM 03.38 alphabet with its extension table, and a segmenter. A message of up to 160 GSM characters is one segment, a joined one carries 153 per segment. Anything outside the alphabet goes as UCS-2, 70 characters in one segment and 67 per joined segment, an emoji counting as two. An extension character such as a brace costs two and is never split from its escape. This is the number a tenant is billed for. |
| `app/smsgate/smpp.py` | An SMPP 3.4 PDU codec and a transceiver client: bind, `submit_sm` with a window of unanswered requests, joined messages through the `sar_*` TLVs, `deliver_sm` receipts parsed into message id and final state, `enquire_link` in both directions, and sequence numbers that wrap before they pass 0x7FFFFFFF. A throttled or queue full answer is its own exception, a timeout after the request was written is `SubmitUnknown` and never retried inside the client, and the password is in no repr or message. |
| `app/smsgate/tendlc.py` | The A2P 10DLC registry: brand types and their campaign and daily limits, a campaign per use case with required STOP and HELP replies, numbers linked to one campaign, recorded opt-ins, opt-outs kept per tenant and sending number, a `check_send` that says why a send is refused, marketing quiet hours in the recipient's own time zone and a daily cap in segments. |
| `app/smsgate/service.py` | The product around the four parts: the registry read from Postgres, one outbox row per request key, rows claimed with `FOR UPDATE SKIP LOCKED`, receipts written back, inbound STOP, START and HELP answered, and the tenant's prepaid wallet charged per segment. |
| `app/smsgate/dispatch.py` | An idempotent queue with least cost routing, a token bucket per provider, failover that does not spend an attempt when a provider throttles, exponential backoff with jitter, a circuit breaker, a dead letter state and receipt handling that marks a joined message delivered only when every segment is. |

## What happens when something goes wrong

| Situation | What the code does |
|---|---|
| The SMSC answers throttled or queue full | The client raises `Throttled` carrying the segments it did accept. The dispatcher pauses that provider and tries the next cheapest, and a later try continues the same joined message with its own reference and skips what was accepted. |
| A refusal that retrying cannot fix (bad destination, bad message length) | The message is dead at once. |
| A timeout or dropped link after the PDU was written | `unknown`. Nothing is resent, because the SMSC may have taken it and a second send is a second text to a person. |
| A temporary failure | Retried with a doubling delay and jitter on the cheapest provider that is up, a dead letter after the fifth attempt, and three failures in a row open the breaker for that provider for half a minute. |
| No provider can be connected to or bound | Nothing was submitted, so the text keeps its attempts and waits, for up to twelve hours. After that it is given up as `held_too_long` and its charge paid back; a refund that fails stays owed (`refund_due`) and is made on a later pass. |
| A text that waited | Before it goes it is checked again: a STOP, a recorded request or a removed agreement ends it, and a marketing text whose recipient is now in quiet hours waits for the morning. |
| The database cannot take an inbound text or a receipt | The `deliver_sm` is not acknowledged and is kept in order; nothing is sent while a reply is unstored, since it may be a STOP. If the process stops, the SMSC delivers it again. |
| A request to stop by phone or mail | Staff record it (`POST /api/sms/opt-outs`); it covers every number of the account, and staff can take it back if it was a mistake. The person's own STOP is lifted only by their START. |
| The same request key twice | One message. |
| A receipt for a joined message | Delivered only when all its segments are, undelivered on the first final failure, and a repeat of a receipt changes nothing. |
| A STOP | Recorded against the tenant, the sending number and the person, so another tenant's number is not affected and the next send is refused with its reason. It is confirmed once: a later STOP from someone already opted out is not answered, and the same text delivered again is not listed twice. |

## Ten million a month

Ten million messages in a 30 day month is about 3.9 a second on average. Two things make that number misleading. A message that goes as two segments is two submits, so at an average of about one and a half segments the sustained rate is about six submits a second. And traffic is not flat: a campaign sent at 9 a.m. is a few minutes of load, so the design target is a peak of 50 to 100 submits a second with a queue absorbing the rest. At that size one SMPP bind with a window of a few dozen is comfortable, and the work is in the shape around it:

- Tenants write to a table (Postgres, one row per message, row level security on the tenant, a unique key per tenant and request key so a retry is one message). A worker claims rows with `FOR UPDATE SKIP LOCKED`, which is the durable form of what `Dispatcher.enqueue` and `run_once` do in memory.
- A per provider rate limit and window sized from what each aggregator contract allows, with the least cost route chosen per message and failover when one provider throttles or its breaker is open.
- The compliance gate runs before the row is claimed, so a number without a campaign, an opted out recipient or a send inside quiet hours never reaches a provider.
- Receipts come back on the bind and are matched to the segment ids the submits returned. A message with a missing receipt after a set time is reported as unknown, never as delivered.
- The segment count is written on the row, and billing reads that count, so what a tenant pays for is what was sent.

All of this is built: `migrations/050_sms.sql` and `060_sms_consent.sql` hold the tables with row level security, and `tests/test_sms_db.py` runs the whole path from the request to the SMSC and back.

## Tests

| Check | What it covers |
|---|---|
| `tests/test_smsgate_segments.py` | The alphabet, both limits, the boundaries, extension and surrogate pairs, and a seeded property run that rebuilds the text from its segments |
| `tests/test_smsgate_smpp.py` | Every PDU against hand built bytes, the client against the stand-in (bind, refused bind, throttling, partial acceptance, a silent SMSC, a dropped link, sequence wrap, acknowledgement of `deliver_sm` and `enquire_link`, the window) and a seeded property run |
| `tests/test_smsgate_tendlc.py` | Brand and campaign limits, opt in and opt out per tenant and number, quiet hours in two zones, the daily cap and a seeded property run |
| `tests/test_smsgate_dispatch.py` | Routing, failover, backoff, the breaker, receipts, three runs through the real client and the stand-in and a seeded property run |
| `tests/test_sms_db.py` | The app, Postgres and the stand-in together: registration and consent gates, one send per key, joined parts, a throttled link, STOP before and after queueing, roles, another tenant, and the wallet charge and refund |
| `tests/mutation_check_smsgate.py` | Breaks one guard at a time and requires the named test to be among the failures. Run it in a copy of the repository, because it edits the source in place |

```
python -m pytest tests/test_smsgate_segments.py tests/test_smsgate_smpp.py tests/test_smsgate_tendlc.py tests/test_smsgate_dispatch.py -q
python tests/mutation_check_smsgate.py
```

## Limits

- Stand-in only. Real SMSCs differ on which TLVs they accept, which `data_coding` values they map, how they format a receipt and how they throttle, and each aggregator has its own list.
- No TLS. A real bind usually runs over a VPN or TLS wrapper that the caller supplies.
- The 10DLC numbers are the vendor's published limits at the time they were read. Trust scores, vetting and carrier fees change and are not modelled. Registering a brand and campaign with The Campaign Registry through a vendor API is not done.
- A text is claimed before it is sent. If the server stops in between, the row is marked `unknown` after ten minutes and never sent again by itself.
- A brand is marked verified and a campaign approved by whoever holds the server's agency key, after the registry has ruled on them. Changing a brand's type or tax id, or a campaign's use or marketing mark, puts it back to pending.
- The wallet charge is per segment at the tenant's own `sms_segment` price; a tenant with no such price is not charged.
