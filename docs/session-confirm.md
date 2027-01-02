# Gmail client and the "confirm your session" example

`app/gmail.py` sends a message, lists messages and reads the replies in a thread with the Gmail API, standard library only. `app/session_confirm.py` uses it with the Twilio sender (`docs/sms.md`) to text and email a confirmation request, and marks the session from the client's "yes" or "no" text with one automated reply.

Both were written from the vendors' documentation ([saved pages](vendor-contract/README.md#gmail-google-oauth-and-base44)) and tested against stand-in servers. Nothing here has run against a live Google or Twilio account, and the Base44 function has not been deployed.

## Run it against the stand-ins

```bash
python scripts/session_confirm_demo.py                       # needs Node 20 or newer
python -m pytest tests/test_gmail.py tests/test_session_confirm.py -q
python tests/mutation_check_session_confirm.py               # edits source in place, use a copy
```

The demo starts both stand-ins and the service, calls the Base44 function from Node once, then posts a signed "yes" twice. One recorded run: [test-runs/2026-12-22-session-confirm-demo.txt](test-runs/2026-12-22-session-confirm-demo.txt).

## The pieces

| Route or file | What it does |
|---|---|
| `POST /confirm-session` (bearer token) | `session_id`, `phone` (E.164), `email`, `starts`. Sends the text and the email once. |
| `POST /twilio/inbound` (Twilio signature) | STOP and HELP as before; YES or NO answers the one pending session for that number. |
| `GET /sessions/<id>` (bearer token) | The record and any email replies. |
| `POST /sessions/<id>/cancel` (bearer token) | Closes an open question, so the number can be asked again. An answered session answers 409. |
| `examples/session-confirm/base44-confirm-session.js` | A Base44 backend function that checks the signed-in user and calls `POST /confirm-session`. Twilio and Google secrets stay with the service. |

Settings for `python -m app.session_confirm`: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` or `TWILIO_MESSAGING_SERVICE_SID`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `SESSION_SERVICE_TOKEN`, `PUBLIC_URL` (the address Twilio signs), `SESSION_DB`, `PORT`. The service listens on 127.0.0.1 and expects a TLS proxy in front.

The refresh token needs a scope that can send and read, for example `gmail.send` with `gmail.readonly`.

## What happens when something goes wrong

- A send to Gmail that may have gone out (5xx, timeout, dropped connection, unreadable answer) is never repeated; the record says `unknown`.
- 429 and a 403 rate limit are retried with backoff, up to three times. Any other 403 is not retried. A 401 refreshes the access token once.
- Asking again with the same `session_id` sends nothing. The same id with other details is refused.
- A redelivered inbound webhook changes nothing and sends nothing.
- If both channels certainly failed, the record is dropped and the route answers 502, so the request can be made again. If only one failed, the record keeps which one, and there is no resend route.

## Limits

- One open question per phone number, so that "yes" has one meaning. It closes after five days, or when cancelled; a "yes" that arrives after that marks nothing.
- A request cut off while sending shows `unknown` when asked again after five minutes, and is not resent: cancel it and ask under a new `session_id`.
- Email replies are shown, not acted on. Confirmation is by text only, and nothing polls the mailbox.
- Gmail calls are plain REST: no push notifications, attachments or HTML mail.
- The example takes phone and email from the request; a real app should load them from its own session record.

## Checked

67 passed in 56.12s on 2026-12-22, including 25 seeded random runs of asks, replies, redeliveries and vendor faults; 17 of 17 breakages caught (python tests/mutation_check_session_confirm.py).
