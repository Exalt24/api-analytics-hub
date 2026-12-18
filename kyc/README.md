# KYC vendor connector (Sumsub)

A small connector for an identity verification vendor, written from Sumsub's public API documentation: a signed API client, a webhook receiver that checks the vendor's signature over the raw bytes, and a SQLite store that applies each webhook once. Standard library only.

**Register, stated plainly:** it was built from the saved vendor pages in [docs/vendor-contract/sumsub](../docs/vendor-contract/sumsub/README.md) and tested only against a stand-in server I wrote from those same pages. It has never run against a Sumsub account, sandbox or production, so a misreading of the documentation would not show up in these tests.

## What it does

- **Signed requests.** `sumsubkit/signing.py` builds `X-App-Access-Sig` as a lowercase hex HMAC-SHA256 over timestamp, upper case method, the path with its query and the exact body. The client signs again on every retry, because the vendor refuses a timestamp more than a minute old.
- **Applicants.** `SumsubClient` creates an applicant for a verification level (`POST /resources/applicants?levelName=...`), looks one up by your own `externalUserId`, and reads the review status. Creating the same `externalUserId` twice returns the existing applicant instead of failing.
- **Retries.** Transport errors, 429 and 5xx are retried with a growing delay; any other 4xx is not, because repeating a refused request only repeats the refusal.
- **Webhooks.** `Receiver.handle(headers, raw)` checks `X-Payload-Digest` over the raw body with the algorithm named in `X-Payload-Digest-Alg` (SHA-256 and SHA-512; the legacy SHA-1 only when switched on), in constant time, before it parses anything. A bad signature answers 401, an unreadable body answers 400 and is kept as a dead letter (a hash and a size, never the body), a store failure answers 500 so the vendor resends.
- **Applied once, in order.** Each delivery is claimed and applied in one transaction, so a crash between the two cannot leave a claimed delivery that changed nothing. A repeated delivery is a no-op, and an older event never overwrites a newer one.
- **Outcomes.** A completed review with GREEN becomes `approved`; RED with a FINAL reject type becomes `rejected`; RED with any other type becomes `resubmission_requested`; anything not completed is `pending`. Test and sandbox events are ignored unless sandbox is switched on.

## Run it

```bash
cd kyc
python -m pytest -q            # 109 tests
python mutants.py              # breaks one guard at a time, the suite must go red
SUMSUB_WEBHOOK_SECRET=<key> python receiver_server.py   # POST /webhooks/sumsub on localhost
```

## What was measured

Both runs are saved with their date in [docs/test-runs](../docs/test-runs/).

| Check | Result on 2026-12-18 |
|---|---|
| Test suite | 109 passed in 12.28 s ([record](../docs/test-runs/2026-12-18-kyc-pytest.txt)) |
| Breakages | 25 of 25 caught: signature order, body left out, method case, any digest accepted, SHA-1 always accepted, unknown algorithm, retrying every 4xx, first signature reused, 409 handling, ids unchecked, test and sandbox events applied, store failure answering 200, a bad signature answering a retryable code, an unreadable body not kept, GREEN and FINAL and RETRY mapping, an answer applied before completion, an unstable delivery key, a stale event overwriting a newer one, a duplicate reported as applied, a failed delivery staying claimed ([record](../docs/test-runs/2026-12-18-kyc-mutants.txt)) |

The stand-in server (`standin/sumsub_standin.py`) checks the signature and the one minute window like the vendor page says, can drop a connection after an applicant is created, can answer a chosen status a chosen number of times, and re-sends a webhook up to five times after a failure, stopping at once on 401, 403 and 404 as the webhook page says. The vendor's real delays (1 minute up to 18 hours) are not simulated; the tests use zero delay.

## Limits

- Never run against a Sumsub account. The sandbox is documented as available; this connector has not used it.
- The saved pages do not say what creating an applicant with an existing `externalUserId` answers. The connector treats 409 as "look it up", and the stand-in answers 409. That is an assumption, held in `SumsubClient.create_applicant`.
- SQLite, not Postgres, so the store suits one process. A second writer process would need the same two statements on a database with row locks.
- Applicant creation covers `externalUserId`, email, phone and country. Documents, questionnaires, business verification (KYB) and AML screening calls are not built.
