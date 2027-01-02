# Prepaid wallet and billing ledger

A module of the hub (`app/billing/`, migration `012_billing.sql`, `scripts/billing.py`) for a multi-tenant SaaS that sells prepaid credit: each tenant has a wallet, tops it up through a payment provider (the official `stripe` SDK, or a hand written client for the same interface), is charged per use at its own prices, can be refunded, and may hold a subscription whose invoices add included credit. Every movement of money is one balanced entry in a double-entry ledger.

**What was and was not run.** The official `stripe` SDK provider ([`stripe_sdk.py`](../app/billing/stripe_sdk.py)) was run against stripe-mock, Stripe's own local mock server, and against a stand-in on the SDK's transport; see [The Stripe SDK provider](#the-stripe-sdk-provider). The rest of this page was run against a fake payment provider ([`fake_provider.py`](../app/billing/fake_provider.py)) written from Stripe's official documentation ([the saved pages and the lines relied on](vendor-contract/README.md)). Those runs involved no Stripe account, real money or card data, and their only network use was fetching Stripe's public pages. The SDK provider and the webhook receiver have since been run against a Stripe test sandbox (what ran is written down under [The Stripe SDK provider](#the-stripe-sdk-provider) and in the payout notes below); nothing has run in live mode, and the fake was written from the same pages as the client, so it cannot catch a misreading of them. The module never sees a card number: a payment method is a provider token (`pm_...`) and the tests use two invented ones, `pm_fake_ok` and `pm_fake_declined`.

## The plain answer: duplicate charges, accurate records, failed payments

**How a duplicate charge is prevented.** Every command that moves money carries an idempotency key. The same key with the same request returns the first result and writes nothing; the same key with a different request is refused loudly. The payment row, with the key we will send the provider, is saved before the provider is called, and every retry (after a 429, a 5xx or a timeout) sends that same key, so the provider answers with the first result instead of charging again. If every attempt is lost we look the payment up before we ever create another, and an unknown outcome is settled later with the same key. Provider events are written once by their event id, in the same transaction as the ledger lines they cause, and the money is also keyed on the payment, the invoice or the refunded total, so a second event for the same thing credits nothing. Two requests at the same time are serialised by a lock on the wallet.

**How the records stay accurate.** The ledger is double entry and append only: each business event is one transaction whose lines add up to zero, the database refuses one that does not, a wallet cannot go below zero, and a mistake is corrected by another transaction with who and why, never by an edit. A reconciliation function re-derives every balance from the entries and fails loudly if anything disagrees; statements and reports are read from the entries.

**How failed payments and failed requests are handled.** A declined card is recorded with the provider's own code and a notice, credits nothing and is not retried. A rate limit or a server error is retried with backoff and the same key. A timeout whose outcome is unknown is never answered with a second charge. A failure event never undoes a success, a refund that arrives before its payment is held and applied when the payment is, and a fault while applying an event rolls the whole delivery back so the provider's retry applies it cleanly. The sections below show where each of these lives and the test that proves it.

## The ledger

Money is an integer in minor units with its currency beside it, like the rest of the hub. Each tenant has five accounts for each currency it uses:

| Account | Holds | Normal balance |
|---|---|---|
| `wallet` | what the customer can spend (a liability: we owe it) | credit, so stored as zero or below |
| `platform_revenue` | usage charged, and the part of a subscription payment that is not credit | credit |
| `provider_clearing` | money the provider has taken or given back for us | debit |
| `refunds` | usage credited back as a service credit | debit |
| `adjustments` | what an admin added or removed, and subscription credit worth more than the payment | either |

An entry is a signed integer, debit positive and credit negative, so the lines of one transaction add up to zero. A wallet holding 50.00 has a balance of -5000; the module reports its negation as what the customer can spend.

| Event | Lines |
|---|---|
| top-up of 5000 | debit `provider_clearing` 5000, credit `wallet` 5000 |
| usage of 700 | debit `wallet` 700, credit `platform_revenue` 700 |
| refund of 2000 of a top-up | debit `wallet` 2000, credit `provider_clearing` 2000 |
| service credit of 300 | debit `refunds` 300, credit `wallet` 300 |
| admin adjustment of +n (or -n) | debit `adjustments` n, credit `wallet` n (or the reverse), with a reason |
| subscription invoice paid | debit `provider_clearing` paid, credit `wallet` the included credit, credit `platform_revenue` the rest |

### Invariants, and where each is enforced

Every one of these is enforced by the database, so a script, a manual insert or a bug in this package cannot skip it. The request role (`app_request`) is the one the tests connect as; the connection pool refuses to start as a superuser.

| Invariant | Enforced by |
|---|---|
| The lines of a transaction sum to zero, and there are at least two | a deferred constraint trigger (`billing_entry_balanced`, `billing_transaction_has_lines`), so lines can be written one at a time and the check runs once at commit |
| An account, its entries and their transaction share a tenant and a currency | composite foreign keys, so no line mixes currencies |
| Entries and transactions are never updated or deleted | a trigger that holds for the table's owner too, and no `UPDATE` or `DELETE` grant for the request role; a tenant's removal cascades |
| A wallet never goes below zero | `wallet_never_overdrawn` check on the stored balance, which the entry trigger moves in the same statement |
| Nobody writes a balance | the request role can insert an account with its identity columns only; `billing_apply_entry` (security definer) is the one writer |
| Usage charged equals price times quantity | `usage_is_price_times_quantity` check |
| An adjustment carries a reason | `adjustment_needs_a_reason` check |
| A failed payment is never credited; a refund never exceeds what was paid | `failed_never_credits`, `credit_within_payment`, `refund_within_credit` checks |
| A provider event is applied once | unique `(tenant_id, provider_event_id)`, and a unique `(tenant, kind, provider_ref)` for the money it moved |
| One tenant never sees another's rows | row level security enabled **and forced** on all ten tenant tables, one policy reading `app.tenant_id` |

The reconciliation function `billing_discrepancies(tenant)` proves the books agree: it returns one row for every stored balance that differs from the sum of its entries, every transaction that does not sum to zero or has fewer than two lines, and every payment whose credited or refunded total differs from the ledger. `reports.reconcile` adds the trial balance of each currency (every entry added up is zero) and the no-wallet-below-zero check; an empty result is the proof, and `assert_reconciled` raises `ReconciliationFailed` so a caller cannot carry on over bad books.

## The money commands

Every command that moves money runs in one tenant transaction and follows the same order (`wallet.py`):

1. **Take the wallet's lock** (a transaction scoped advisory lock keyed on the wallet account, then read the balance). Commands for one tenant and currency run one after the other, and the second sees what the first committed. It is an advisory lock, not `select for update`, because `FOR UPDATE` needs an `UPDATE` grant and the request role must never be able to write a balance.
2. **Look for the idempotency key.** The same key with the same request returns the original result (`status: replayed`) and writes nothing. The same key with a different request raises `IdempotencyConflict`, loudly, and writes nothing. The request is hashed from the command and its parameters; the key is scoped to the tenant.
3. **Check the funds.** A debit that would take the wallet below zero returns `insufficient_funds` with the shortfall and records nothing at all. The database would refuse it as well; the module keeps ordinary traffic away from that refusal, and if the database refuses anyway it is raised as `LedgerInvariantViolation` and never turned into a polite answer.
4. **Write one transaction**, then let the deferred trigger check it.

`top_up`, `debit_usage` (metering at the tenant's own price table, `billing_usage_price`), `refund_topup`, `refund_usage` (a service credit) and `adjust` (admin, reason required) are in `wallet.py`. A top-up and a refund are also keyed on the **provider's object** (the payment intent, the payment intent and the refunded total), so two routes to the same payment credit it once whatever key either used.

## How the duplicate charge is prevented

A duplicate charge has four sources, and each has its own guard:

| Source | Guard |
|---|---|
| The customer's request is sent twice (a retry, a double click, two workers) | `start_topup` stores a `billing_payment` row under our idempotency key **before** the provider is called; a second request with the same key finds it and calls nothing, with a different amount or method it raises `IdempotencyConflict`. Ten concurrent copies make one row and one provider call (tested). |
| A request to the provider times out, or its answer is lost, after it ran | The provider key is stored on the row before the call and every attempt sends that same `Idempotency-Key`, so the provider answers with the first result (`Idempotent-Replayed: true`) and charges once. If every attempt is lost the client looks the intent up by the metadata it put on it, and if that finds nothing (search lags) it reports an unknown outcome and **never creates again with a new key**; `refresh_payment` settles it later with the same key. A test proves a lost response then a retry leaves exactly one charge at the provider. |
| The provider sends the same event twice, or two events for one payment | The event id is unique per tenant and is written in the same transaction as the ledger lines, so the second delivery writes nothing. Stripe's page says "In some cases, two separate Event objects are generated and sent", so the money is also keyed on the payment, the invoice or the refunded total, not on the event: two event objects for one payment credit once. |
| Two routes reach one payment (the event and a status check) | Both end in `wallet.top_up`, keyed on the provider's payment id; whichever runs second finds the first's transaction. |

## Accurate records

The ledger is double entry and append only, so a figure is never edited: a mistake is corrected by another balanced transaction, with who and why. A stored balance is only ever moved by the trigger that inserts an entry, and `reconcile` re-derives it from the entries. Each transaction keeps its actor, its reason, its idempotency key, the hash of what was asked, and the provider's id for what caused it. Webhook events are stored whole (`billing_webhook_event.payload`) with their final status and the reason, so an event that was ignored or held can be explained later. The statement and the daily report are read from the entries, never from a stored total, so they can disagree with a balance and show it.

## Failed payments and failed requests

- **A declined card** (`card_error`, HTTP 402) is a clear answer: the payment row becomes `failed` with the provider's code (`decline_code` first), a notice is queued in `billing_notification`, nothing is credited, and the request is **not retried**. The table forbids a failed payment with credit. Asking again with the same key returns the failure and does not call the provider.
- **A failure event** (`payment_intent.payment_failed`) is recorded and noticed but never credits, and never undoes a success already recorded; a success that comes after a recorded failure is credited once, because the provider has the last word.
- **429 and 5xx** are retried with exponential backoff (a `Retry-After` is honoured, capped at 30 seconds) and the same idempotency key. If the attempts run out and only 429s were seen nothing was created, so the payment stays `created` and can be asked again; if a 5xx or a timeout was seen the outcome is unknown and is settled with the same key.
- **Another 4xx** (a bad parameter, an `idempotency_error`) is recorded as a failed payment and not retried.
- **A card that asks the buyer to confirm** (3-D Secure, `requires_action`) is refused with `authentication_required` and its intent cancelled: the hub has no screen for that step. Another card, a bank debit or the wallet can pay.
- **A payment cut off while being sent** (a stopped process) holds its invoice for 15 minutes; the next payment or void then asks the provider, settles one it holds and gives up one it never had, creating nothing. One whose answer was lost (`unknown`) is treated the same after two hours, longer because the provider's search can run behind.
- **A subscription invoice that fails** moves the plan to `past_due` and queues a notice; it never credits.
- **A refund the wallet cannot cover** (the customer already spent the money) is stored as held with one notice, however often it is tried, and applied by `reprocess_held` when the balance allows. The wallet cannot go negative, so the provider's refunded total may exceed ours only while such an event is held.

## The webhook receiver

`webhooks.receive` (and `handle_http`, which turns it into a status and a body) does three things in this order. Details are in the module's docstring.

1. **Verify first.** `signature.verify` checks the `Stripe-Signature` header exactly as Stripe documents: `t` and `v1`, an HMAC SHA256 over `timestamp.payload` keyed with the endpoint secret (the raw body bytes, never a reserialised one), a constant time compare against every `v1`, several `v1` values accepted while a secret is rolled, only scheme `v1` honoured, and a recency window (300 seconds by default, applied to the absolute difference, and a tolerance of zero or less refused). Nothing is read, looked up or written for an event that fails. The sender is told only `400 invalid webhook`; the reason goes to our log.
2. **Route.** The event arrives before anyone knows whose it is. The receiver asks the narrow `billing_router` role (it can read payments and subscriptions for their provider ids, and nothing else) and routes by **our** rows: the payment's provider id or our payment id, the subscription's customer or subscription id. A body that names another tenant than the one its payment belongs to is refused. An event with nothing of ours to match (a refund that beat its payment) is answered `503` so the provider sends it again.
3. **Write once.** One tenant transaction inserts the event row, applies the handler inside a savepoint and records the final status. A handler fault rolls the whole delivery back, the answer is a 5xx and the provider's retry applies it; a known refusal (a payment of another amount than we asked for, a subscription we do not hold) is stored as `held` with its reason. A body that is missing a field the handler needs can never apply by trying again, so it is stored as `dead` at once, and a held event that has been tried five times becomes `dead` too (see Dead letters below).

The endpoint is `POST /api/billing/webhooks/stripe` ([`app/api/stripe_webhook.py`](../app/api/stripe_webhook.py)). It takes no credential, because the signature over the raw body is the authentication. It answers 200 for an event that was applied, repeated, ignored or held, 400 for one that is not authentic, stale or malformed (the reason goes to the log and never into the body), and 503 for one nobody of ours owns yet, so Stripe sends it again, and when no `STRIPE_WEBHOOK_SECRETS` (comma separated, two while a secret is rolled) is configured. The routing connection uses the narrow `billing_router` role.

| Event | Effect |
|---|---|
| `payment_intent.succeeded` | credit the wallet once (the amount must match what we asked for, else held) |
| `payment_intent.payment_failed` | record the failure and a notice, never credit |
| `charge.refunded` | reverse exactly the newly refunded part of the charge's `amount_refunded`; an older or repeated total reverses nothing |
| `invoice.paid` | book the payment, the plan's included credit in proportion to what was paid (rounded down), the rest as revenue; the plan is active again |
| `invoice.payment_failed` | `past_due` and a notice; nothing credited |
| `customer.subscription.updated` | the provider's status (mapped, or kept as `provider_status` only when unknown) and the plan by price id |
| `customer.subscription.deleted` | `canceled`, which is final, and a notice |
| `charge.dispute.created` | a dispute whose status does not start with `warning` has already taken the funds out of our Stripe balance, so the same amount stops being spendable: wallet to `disputes`, for what the wallet still holds up to the disputed amount, and the rest is `shortfall_minor` on the dispute row (a customer who spent the credit is not pushed below zero); a `warning_*` inquiry writes the row only |
| `charge.dispute.updated`, `charge.dispute.funds_withdrawn` | an inquiry that has become a chargeback holds the credit as above; any other change moves nothing |
| `charge.dispute.closed` | `won` puts exactly what was held back in the wallet, `lost` writes it off against `provider_clearing` like a refund, `warning_closed` closes the row; a closing for a dispute we have not recorded yet is held until its opening lands |
| anything else | stored as `ignored` |

**Disputes** are in [`app/billing/disputes.py`](../app/billing/disputes.py), migration `028_billing_disputes.sql`. The money is keyed on the dispute id (`dp_...:hold`, `:won`, `:lost`, unique per kind in the database) as well as on the event id, so a second event object for one dispute, a repeated closing or ten concurrent copies move the wallet once. The dispute row (`billing_dispute`) keeps the amount, the reason, the provider's last status, what was held, the shortfall and how it ended. A dispute on a payment made for an invoice moves no wallet money (invoices book the revenue), so for one only the row and a notice are written. An inquiry can become a chargeback on the same dispute, so `charge.dispute.updated` and `charge.dispute.funds_withdrawn` hold the credit when the status leaves `warning_*` (a `lost` closing does too, if neither arrived); `funds_reinstated` is not acted on, since the closing carries it.

**Dead letters and the audit trail.** Every attempt to apply an event writes one row to `billing_webhook_audit` (the event id, its type, the provider object it was about, the status, the reason and the attempt number); the request role can read and insert it and never update or delete it. A `dead` event stays stored with its reason, is never retried by itself, raises a `dead_letter` notice and is listed by `webhooks.dead_letters`; `webhooks.requeue_dead` puts one back to held with a fresh count and tries it once, after the cause was fixed. An automatic retry that runs because something the event waited for has landed neither counts as an attempt nor writes an audit row unless the event moved.

**Out of order.** Stripe's page says it "doesn't guarantee the delivery of events in the order that they're generated" and not to use `created` for ordering, so the money side needs no order (it is keyed on the object and applied whenever it arrives), a refund that beats its payment is held and applied when the payment is, a canceled subscription cannot be revived by a late event, and the state side applies an event only when its `created` is not older than the newest applied.

## Subscriptions and proration

`billing_plan` (global, read only to the request role) holds a code, a monthly price and the credits included in it. `billing_subscription` is one per tenant: `active`, `past_due` or `canceled`, the provider ids, and the period. A mid cycle plan change (`change_plan`, idempotent on its own key) is computed in code by `proration.prorate`:

- `remaining` is the whole seconds from the change to the period's end, clamped between none and the whole period.
- `credit = old_price * remaining / period` and `charge = new_price * remaining / period`, each **rounded half up** to a whole minor unit with integers only, in `(2n + d) // 2d` form.
- `net = charge - credit`, the difference of the two rounded lines, never rounded again, so the lines a customer sees add up to what they are asked to pay.

The rule reproduces the one worked example on Stripe's proration page (a 10 USD plan to a 20 USD plan halfway through the period bills 5 USD more). The page does not say how Stripe rounds, so the rule is this module's own and nothing claims to match a live invoice to the cent. The money for the difference is billed by the provider; the wallet moves when that invoice is paid.

## Reports

`reports.py`, as markdown and CSV, read from the entries:

- **Statement** (`statement`): opening balance, each line (what the customer can spend changed by, and the running balance), closing balance. Opening plus the lines is the closing balance, and a range ending today agrees with the wallet.
- **Daily revenue and usage** (`daily_report`): for each UTC day the top-ups, subscription credits, usage, refunds, service credits, adjustments, platform revenue and failed payments, and the usage by event type. A failed payment is counted on the day its row was recorded.
- **Reconciliation** (`reconcile`, `assert_reconciled`): above. `scripts/billing.py reconcile` exits 1 and names every disagreement.

A CSV cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return gets an apostrophe in front, because a spreadsheet would run it as a formula and reasons, actors and provider ids are text somebody else chose. Amounts are written from integers and are not run through it, so a negative amount stays a number. A pipe in a markdown cell is escaped.

## Run it

Needs Docker (the compose Postgres) and the repo's Python requirements. From the repo root, in Git Bash. The seed drops the `public` schema of the database it points at, so use the compose database or a scratch one.

```bash
docker compose up -d --wait
. .venv/Scripts/activate                       # macOS or Linux: . .venv/bin/activate
python seed_billing_demo.py                    # applies every migration, loads 2 plans and 2 invented tenants; prints their ids and the next commands
export DATABASE_URL="postgresql://<user>:<password>@127.0.0.1:5433/analytics"   # the compose file's own credentials (compose.yaml)
python scripts/billing.py demo --tenant-a <id A> --tenant-b <id B> --out-dir out     # plays the week, prints and writes the statements, daily reports and reconciliations
python scripts/billing.py --tenant <id A> reconcile
python scripts/billing.py --tenant <id A> statement --currency AUD
python scripts/billing.py --tenant <id A> debit --event-type sync_run --quantity 3 --key try-1    # run it twice: the second says replayed and changes nothing
python scripts/billing.py --tenant <id A> debit --event-type sync_run --quantity 4 --key try-1    # same key, different request: refused
python scripts/billing.py --tenant <id A> simulate-webhook --type charge.refunded --payment <first 8 characters of a payment id> --amount-minor 300 --repeat 2
python scripts/billing.py --tenant <id A> simulate-webhook --type payment_intent.succeeded --payment <...> --tamper       # 400, nothing written
```

The demo is two invented tenants with their own prices for the same events. Orchard Analytics starts on Starter and Birchwood Outfitters on Growth. Over a week of UTC days both are metered; Orchard's second top-up is delivered twice and written once; a top-up with the declined test token fails with `insufficient_funds` and credits nothing; Orchard moves from Starter to Growth part way through the period (credit, charge and bill are printed) and its invoice is booked; a 20.00 top-up is refunded and reversed exactly; a batch of 1000 reports is refused for lack of funds and records nothing; Birchwood gets an admin credit with its reason and then a failed subscription invoice, which makes it `past_due` with a notice. It ends with both tenants reconciled. A second run on the same tenants is refused, because the fake provider's payments live in memory and could not be settled again.

`scripts/billing.py` takes the tenant from `--tenant` or `BILLING_TENANT`. Each run starts its own fake provider, so `refund` teaches the fake the stored payment before asking it. The signing secret is the fake's own; nothing reads a real key. A login role that is not a superuser needs `grant billing_router to <login>` before the receiver can use the router role.

## The Stripe SDK provider

`app/billing/stripe_sdk.py` implements the same `PaymentProvider` interface on the official `stripe` Python SDK (`StripeClient`, async): `create_payment_intent` (confirmed, with `allow_redirects` never so a card top-up needs no return page), `retrieve_payment_intent`, `find_payment_intent` (search by metadata) and `create_refund`. Our idempotency key is passed in the SDK's request options on every POST, and the SDK sends that same key on each retry of a connection error, a 409 or a 5xx. It does not retry a 429, so a rate limit is `ProviderUnavailable` with nothing created, and the payment is asked again with the same key. A connection error or a 5xx that outlasts the retries is `OutcomeUnknown`, because the SDK cannot say whether the request ran; it is settled later with the same key, after a search by metadata.

`stripe_sdk.verify_webhook` checks a webhook with `stripe.Webhook.construct_event` and plugs into `webhooks.receive(..., verify=...)`. It adds what the SDK leaves open: a tolerance of zero or less is refused (the SDK reads it as no recency check), a non-ASCII header is a rejection (the SDK raises `TypeError` on one), and several secrets are tried while one is rolled. The event id dedupe, the routing and the ledger rules are the receiver's and did not change.

What it was run against:

| Layer | What it is | What it proves | What it cannot |
|---|---|---|---|
| stripe-mock | Stripe's own mock server (v0.206.0, Docker), the SDK pointed at it with `api_base` | the SDK's real requests pass Stripe's OpenAPI validation; a wrong key or a wrongly typed amount is refused and mapped | it keeps no state, echoes only a few fields, and sends no webhooks |
| the stand-in on the SDK's transport | `fake_provider.py` under the SDK's httpx client | a decline, a 5xx and a lost response, with the real SDK sending the same key on its retries; one charge at the provider | it was written from the saved pages, so it shares their misreadings |
| our own HMAC code | `signature.build_header` signs, the SDK verifies | two independent implementations of the documented scheme agree | the endpoint secret and the header Stripe really sends |

Those runs sent nothing to api.stripe.com; the test key for stripe-mock is the example from its own error message.

Both directions are tested in `tests/test_billing_stripe_sdk.py` and `tests/test_billing_stripe_sdk_db.py`: a good signature credits once, and a bad or stale signature, a replayed event id, an event for another amount and an event type we do not act on credit nothing more. The seeded simulation (`test_billing_simulation.py`) also runs five worlds with the SDK as the provider and the verifier. Five checkout guards broken by hand were each caught ([the saved output](test-runs/2026-12-10-checkout-mutation.txt)). Eleven guards in `tests/mutation_check.py` aim at these tests alone ([the saved output](test-runs/2026-10-31-stripe-sdk-mutation.txt)). To run the stripe-mock tests locally start it with `docker run --rm -d -p 127.0.0.1:12111:12111 stripe/stripe-mock` (they skip when it is not running; `STRIPE_MOCK_URL` points elsewhere). CI runs it as a service container and fails if it did not start.

## Stripe Checkout for a wallet top-up

`stripe_sdk.StripeSdkProvider.create_checkout_session` opens a hosted Checkout Session (mode `payment`, one line item built from `price_data`, our `success_url` and `cancel_url`) with our idempotency key in the request options, and `payments.start_checkout` is the command around it. It commits our `billing_payment` row first, with the key it will send, and then asks for the session, so asking again with the same key returns the same session and never opens a second one; the same key with different content is an `IdempotencyConflict`. The payment's id goes on the session AND on the payment intent the session will create (`client_reference_id`, `metadata`, `payment_intent_data.metadata`), because a session has no payment intent until the buyer pays, so the row is found again by that id.

Nothing is credited when the session is opened. The signed `checkout.session.completed` event (and `checkout.session.async_payment_succeeded` for a delayed method) is routed by our own row, and `webhooks._dispatch` credits the wallet through the same `settle_succeeded` the payment intent event uses, so the credit is keyed on the intent id and the later `payment_intent.succeeded` for the same payment writes nothing. A completed session that is not `paid` yet is stored as ignored with its reason, a paid session for another amount than we asked for is held and never credited, and a session whose metadata names another tenant is refused as unroutable. `checkout.session.async_payment_failed` records the failure and credits nothing.

What it was run against: the session request against stripe-mock (the OpenAPI check of the SDK's real request) and the events as the repository's own signed ones, because stripe-mock sends no webhooks; the event shapes are from the saved pages, never from a live Stripe account. `tests/test_billing_checkout_db.py` runs both on real Postgres.

## Bank debit (ACH), invoices and commissions

Migrations `022` to `024` add a US bank account (`us_bank_account`) as a way to pay, invoices with line items, and a sales rep's commission. They run through the same provider interface, ledger, idempotency keys and signed events as everything above. Who may do what to them is the [access matrix](access-matrix.md); the partner side of the same portal is [fulfillment.md](fulfillment.md).

**A bank debit does not credit anything when it is created.** `start_topup(..., method_type="us_bank_account", customer=..., mandate=...)` sends the confirmed PaymentIntent with the customer the account belongs to and the mandate they accepted (a debit is in US dollars only, and both are required: refused here before the provider is called, and by a table constraint). The provider answers `processing`, never `succeeded`, because the debit takes days to clear. The payment row is `processing` and the ledger has nothing. The wallet is credited only by the signed `payment_intent.succeeded` event (or by `refresh_payment` asking the provider), and only once.

| What happens at the bank | What we do |
|---|---|
| the debit clears (`payment_intent.succeeded`) | credit the wallet once; a repeat of the event, or a second event object for the same payment, writes nothing |
| the bank returns it after processing (`payment_intent.payment_failed`) | record a failed payment with the provider's code, queue a notice, credit nothing; a repeat writes nothing |
| the answer to the create call is lost | the SDK retries with the same key; one debit exists at the provider |
| a late failure after a success | ignored: a success is never undone |

A return after the debit has already succeeded (an unauthorised debit comes back as a dispute for up to 60 days) is **not handled**.

**The request shape was checked by stripe-mock, and it caught a mistake.** The first version sent `payment_method_types[0]=us_bank_account` with the customer and the mandate, written from memory of Stripe's ACH page. stripe-mock 0.206.0, which validates every request against Stripe's OpenAPI spec, refused it with "additional properties are not allowed": the spec has no `payment_method_types` on a PaymentIntent create. The payment method token is itself the `us_bank_account`, so the request now carries `payment_method`, `customer` and `mandate` and no type; `tests/test_billing_stripe_sdk_ach.py` accepts that against stripe-mock, shows stripe-mock refusing the old shape, and reads the form the SDK actually put on the wire (the fields, the `Idempotency-Key` header, the same key on a retry).

**Invoices** (`invoices.py`, `billing_invoice`, `billing_invoice_line`): draft (lines may change) to open (finalized: the total is the sum of the lines and is fixed, checked by a trigger) to paid, or void from draft or open. The moves are the rows of `billing_invoice_transition`, enforced by a trigger that also asks the access matrix for the action each move needs. A paid invoice is never voided; it is refunded.

- **Pay from the wallet.** The wallet is debited and revenue credited in the transaction that marks the invoice paid; not enough credit writes nothing and answers `insufficient_funds`.
- **A card or bank payment the provider never received** (it refused every try) answers `not_sent`. Nothing was created there, so the same key may be sent again, and the invoice may also be paid another way or voided.
- **Pay by card.** A PaymentIntent for the total through the existing provider interface (same key, same retries). The invoice is settled from the provider's answer or from the signed event, whichever comes first; the other finds it paid. The wallet is never touched (a table constraint: a payment made for an invoice cannot credit the wallet).
- **Pay by bank debit.** The same, but the invoice stays **open** and the payment `processing` until the signed event. A return leaves the invoice open, books nothing and lets it be paid again under a new key. While a payment is in flight the invoice can be neither paid again nor voided (a unique index allows one live payment for an invoice, and the code says so first).
- **Refund** in full or in part, never past the total. A wallet payment is refunded to the wallet at once. A card or bank debit payment asks the provider for a refund of the payment's intent (the refund that already exists, with a key derived from ours, so asking twice refunds once), records the request in `billing_invoice_refund` before the provider is asked, and books it when `charge.refunded` arrives. While the provider has not answered one, the same amount sent again asks about that refund and another amount is refused, so a lost answer never refunds twice. A refund the provider later rejects (`refund.failed`) is taken back out of the refunded total, its commission is given back and staff are told. Booking is as for a top-up: the event carries the refunded total, so an older, repeated or equal total reverses nothing and a total above the invoice total is held.
- **Void** a draft or an open invoice with no payment in flight.

Why the invoice is ours and not a Stripe Invoice object: paying from the wallet is something Stripe cannot see, so the invoice is a record in our ledger and only card and bank debit payments go to the provider, through PaymentIntents. No Stripe `invoices` call is made.

**Commissions** (`commissions.py`): when an invoice is paid, the sales rep assigned to its clinic earns `total * rate_bp // 10000` (basis points, integer minor units, rounded down; the rate is the assignment's at that moment and is stored on the row). A refund reverses it to the commission on what is still paid, worked from the cumulative refund so rounding cannot drift: after any run of partial refunds the net is exactly the commission on the part still paid, and after a full refund it is zero. A clinic with no rep earns nobody anything. The table is append only, one accrual for each invoice, the net of an invoice cannot go below zero, and `billing_invoice_discrepancies()` (part of `reconcile`) reports a commission that is not the rate, a paid invoice with no ledger payment, a refunded total the ledger does not hold and an unpaid invoice with a ledger payment.

**Proved by** `tests/test_billing_ach_db.py` (15 tests), `tests/test_billing_stripe_sdk_ach.py` (9), `tests/test_billing_invoices_db.py` (35: every route above, the ledger invariants for the two new kinds of transaction, 12 seeded random worlds of 14 steps checked against a model of the wallet, each invoice and each commission, with the books reconciled after each) and `tests/test_portal_guards_db.py`.

## Stripe Connect for a marketplace

`app/billing/stripe_connect.py` is the part a marketplace needs when a provider (a groomer, a vet, a sitter) is paid out of what a customer pays the platform. It uses the official `stripe` SDK in integer minor units, reuses the error translation of the SDK provider above, and puts an idempotency key on every call that moves money.

- **The split.** `split(amount, fee_bp)` takes the platform fee as basis points of the charge, rounded down to whole minor units, and the provider keeps the rest, so the two parts always add up to the charge. A test runs 2,000 seeded random charges and checks that no unit is lost or invented and that the fee is the largest whole fee not above the exact percentage.
- **Two charge shapes.** A destination charge is one PaymentIntent with `transfer_data[destination]` and `application_fee_amount`, and Stripe moves the provider's share when it succeeds. Separate charges and transfers take the payment first and send money later with `create_transfer`, tied to one charge by `source_transaction` or to a booking by `transfer_group`; `reverse_transfer` takes money back from the provider when a booking is refunded.
- **The account lifecycle.** `create_connected_account` makes an Express account asking for the card payments and transfers capabilities, `create_account_link` returns the hosted onboarding page, and `payouts_enabled` on `retrieve_account` says whether the provider can be paid yet. `create_payout` pays a connected account's own balance to its bank and is sent with the `Stripe-Account` header, so it runs as that account.
- **The events.** `classify_event` turns `payout.paid`, `payout.failed` (with the bank's failure code), `transfer.reversed` and `account.updated` into the platform's own kinds; an account counts as ready only when charges and payouts are both enabled. A signed payout event is verified by the SDK's `construct_event` first, and a tampered one is refused.
- **What the events change.** The webhook receiver applies four of them to rep payouts (`app/billing/payout_events.py`, `migrations/064_payout_events.sql` and `065_payout_bank_problem.sql`). `transfer.reversed` records how much came back (`reversed_minor`), so that much is owed again; Stripe sends the running total, so a repeat or a late, smaller figure changes nothing, and a reversal that lands while the transfer is still being answered is kept. `account.updated` sets `account_ready` in the payout listing, and an older event never overrides a newer one. `payout.failed` queues a notice with the bank's failure code and keeps it as `bank_problem` beside the rep in the payout listing, which also names each rep; a later `payout.paid` clears it. `GET /api/portal/notices` lists what billing queued for a person (this, disputes, a past due subscription, an event set aside) to whoever manages payments. Add them to a Stripe webhook endpoint for `POST /api/billing/webhooks/stripe`, the three connected account events (`account.updated`, `payout.failed`, `payout.paid`) on an endpoint that listens to connected accounts, and put both signing secrets in `STRIPE_WEBHOOK_SECRETS`. `tests/mutation_check_payout_events.py` breaks thirteen of these guards one at a time and each is caught by a named test.
- **Paying sales reps.** The ordering portal pays the commission of its reps this way (`app/billing/payouts.py`, `migrations/054_commission_payouts.sql`): an admin opens a rep's account at `POST /api/portal/commissions/payout-accounts`, which answers with Stripe's own onboarding page, and sends what is owed at `POST /api/portal/commissions/payouts`; a rep reads their own at `GET`. Owed is the commission earned less the refunds and the payouts that did not fail. A payout is written down before Stripe is asked and keyed by its own id, a refusal leaves the money owed and a lost answer stays counted (`unsettled_minor` in the listing, `needs_settling` on the payout) until it is settled, by `POST /api/portal/commissions/payouts/{payout_id}/settle` or by the same request again. Stripe forgets an idempotency key after a day, so settling first looks for a transfer carrying the payout's id and sends one only when there is none (`tests/test_commission_payouts_db.py`, over Postgres, stripe-mock and a stand-in that has forgotten the key).

**What was run.** `tests/test_billing_stripe_connect.py` (22 tests, [the saved output](test-runs/2026-12-11-stripe-connect-pytest.txt)) sends every call through the SDK to stripe-mock v0.206.0, which checks each request against Stripe's OpenAPI spec and refuses a misnamed parameter, and a recording transport reads the form the mock was sent: the fee amount, the destination, the idempotency key, and the account header on a payout and not on a charge. `tests/mutation_check_stripe_connect.py` breaks ten guards one at a time (a fee rounded up, a fee over 100 percent, a zero amount, a missing fee, a missing destination, a payout without the account header, an unchecked key, an account called ready without payouts, a dropped failure code, a partial reversal booked as a full one) and each is caught by a named test ([the saved output](test-runs/2026-12-11-stripe-connect-mutation.txt)). stripe-mock keeps no state and sends no webhooks, so the event shapes come from Stripe's documented objects and not from a live account. Those runs involved no Stripe account.

**Against a Stripe test sandbox (2026-12-31, no real money).** On the deployed API with the sandbox's secret key: a 90.00 USD invoice was paid with a test card, Stripe's own `payment_intent.succeeded` delivery reached the webhook and was booked, 4.50 USD of commission was owed to the sales rep, the rep's Express account and onboarding link were created, and a payout asked for before onboarding was refused by Stripe (`insufficient_capabilities_for_transfer`), recorded as failed, with the money still owed. The rep's account was then replaced by a test account verified through Stripe's API (Stripe's own onboarding page asked the automated browser for a captcha after the bank step): Stripe's `account.updated` marked the rep ready, the payout was made as a transfer and read `paid`, reversing 1.00 USD of it at Stripe made 1.00 owed again, and reversing the rest set the payout to `failed` with all 4.50 owed, both through `transfer.reversed`. A payout to the rep's bank was then made to fail with Stripe's test account number for it: `payout.failed` put the bank's refusal (`no_account`) beside the rep on the payout listing, and a later payout to a working test account cleared it through `payout.paid`. The wallet ledger above does not book these transfers: a payout is recorded in its own table, and a marketplace ledger would add a payable account per provider on the same double-entry rules.

## Tests and mutation controls

Eleven test files (`tests/test_billing_*.py`, plus `tests/billing_fixtures.py`; the two SDK files are described above):

- `test_billing_signature.py` and `test_billing_proration.py` (pure): the header, tampering of every byte over seeded random bodies, the window and its edges, rotation, downgrade, malformed headers; the proration against an exact fraction oracle over a generated table and Stripe's worked example.
- `test_billing_provider.py` (pure, an httpx mock transport): the request shape, the same key on every retry, backoff, a card error not retried, the lost-response trap ending in one charge over many seeded failure patterns.
- `test_billing_ledger_db.py`, `test_billing_payments_db.py`, `test_billing_webhooks_db.py`, `test_billing_reports_db.py` (Postgres, as the request role): the migration twice, forced row level security with negative tests (tenant A cannot see or write tenant B's rows in any table, the request role cannot edit the ledger or write a balance, the router cannot read the ledger), unbalanced, one-line and cross-currency transactions refused at commit, the overdraft refused by the module and by the database, a 30-debit race against a wallet that covers ten, 20 concurrent copies of one debit, ten concurrent copies of one webhook, a fault that rolls the event back with the ledger, held and out-of-order events, the reports and the CSV neutralising.
- `test_billing_simulation.py`: seeded worlds of failures, retries, duplicate, late, tampered and stale events, refunds in pieces and concurrent bursts, checked against invariants after every step and again at the end (one charge at the provider for each payment asked for, each credited once, the wallet equal to what came in less what went out).
- `test_billing_demo_cli.py`: the demo's facts and the command line, including exit 1 on bad books.

- `test_billing_disputes_db.py` (Postgres, as the request role): a dispute held, won and lost with the books reconciled each time, a customer who already spent the credit, a warning inquiry, a tampered or stale or wrongly signed dispute, a replayed event id, a second event object and ten concurrent copies, a closing that beats its opening and a dispute that beats its payment, a fault after the claim that must not lose the dispute, a malformed event and an event held five times going dead and coming back with `requeue_dead`, the audit row for a dispute, a refund and a cancellation and the trail refusing an update and a delete, tenant isolation, and 25 seeded worlds of late, repeated and reordered dispute events checked against a model of the wallet. `test_billing_stripe_webhook_http_db.py`: the route's 200, 400 and 503 answers and a refund, a dispute and a cancellation applied through it.

`tests/mutation_check_stripe_webhooks.py` carries 21 guards for the dispute handling, the dead letter state, the audit trail and the migration (a skipped signature check, a replayed event id applied twice, a second event object applied again, a dispute or a refund applied before its payment was credited, a fault between the claim and the apply absorbed so the dispute is lost, a hold that ignores what the wallet holds, a win that gives nothing back, a loss that gives the credit back, a warning that moves money, a closing before its opening ignored, a closing applied twice, tries not counted, a malformed event held instead of dead, no notice, no audit row, an audit trail that can be edited, and the two row level security policies), each requiring a named test to go red; the result is in [the saved output](test-runs/2026-12-01-stripe-webhook-mutation.txt). Run it in a copy of the repository, because it edits source in place.

`tests/mutation_check.py` carries 35 guards for this module (and 11 more for the Stripe SDK provider, listed above), each breaking one rule and requiring the scoped billing suite to go red: the balance trigger and its two-line minimum, append only (the trigger and the grant), the overdraft check (in the database and in the module), the wallet lock, same key same result, same key different request, event dedupe, the signature check, the stale timestamp, the v0 downgrade, the constant time compare, a failed payment carrying credit, a late failure after a success, refund reversal (the new part only, and a held refund), a refund over what is refundable, a retry without the idempotency key, an unknown payment settled with a new key, a card error retried, proration rounding, an older subscription event over a newer state, a swallowed fault, tenant isolation (the ledger policy, the payment policy, forced security, the router grant), the usage-amount check, the adjustment reason, and CSV formulas. Run it in a copy of the repository, because it edits source in place. The result of the run is in [the saved output](test-runs/2026-10-30-billing-mutation.txt).

## Not done

- **No live mode and no money.** The SDK provider is tested against stripe-mock and the stand-in, the hand written client against the stand-in, and a Stripe test sandbox has run only the steps written down on this page. Live mode, bank debits, card declines, refunds and disputes have not been run against Stripe.
- **The SDK accepts a timestamp in the future.** `construct_event` refuses an old timestamp but not a future one, as Stripe's libraries do; the hand written verifier refuses both. A future dated event still needs a valid signature.
- **No card data.** The module holds a provider token and never a card number; collecting a card (Elements, a hosted page) is the front end's job and is not built here.
- **No tax and no invoice PDFs.** Amounts are what was charged; nothing computes a tax or renders an invoice.
- **No currency conversion.** A wallet is for one currency; an invoice in another currency than its plan is held, and a plan change cannot change currency.
- **No scheduler.** Nothing renews a subscription, retries a held event, expires a stuck payment or runs the reports on a clock; each is a function or a command.
- **Stripe has called the endpoint for few event types.** A test sandbox delivered `payment_intent.succeeded`, `account.updated`, `transfer.reversed`, `payout.failed` and `payout.paid` to `POST /api/billing/webhooks/stripe` on the deployed API and each was applied. Refunds, disputes and cancellations have only been delivered by the tests (httpx on the ASGI app), built from the shapes on the saved events page and signed with the documented scheme. The dispute object's fields (`payment_intent`, `amount`, `status`) are read as Stripe documents them; the object's own page is not among the saved pages.
- **Disputes on a payment made for an invoice move no wallet money**, and a dispute on a bank debit is handled like one on a card (the event is the same); a debit the bank returns before it succeeded is a failed payment, not a dispute. Evidence submission, the dispute fee and the funds withdrawn and reinstated events are not modelled.
- **No Stripe Invoice objects.** Invoices are records in our ledger; card and bank debit payments for them go through PaymentIntents. Nothing creates, finalizes or voids an invoice at Stripe, and no hosted invoice page or PDF exists.
- **It answers after it has applied the event**, where Stripe's page asks for a quick 2xx "before any complex logic". The work is one short database transaction; a slow handler would need the event queued first.
- **Event order within one second is not resolved.** The page says not to use `created` for order; the state side does and applies events that share a second in arrival order. The remedy the page names (retrieve the subscription from the API) is not implemented. The money side does not depend on order.
- **Access is not revoked** for a canceled or unpaid subscription (the module has no access control), and `invoice.paid` does not re-read the subscription before extending anything, as the page advises.
- **A refund the wallet cannot cover is held, not recorded as a debt.** The provider has already given the money back; the customer's spent credit is not clawed back below zero.
- **Backdated entries** (`at`, used for a provider event's own time and by the demo) are checked against the balance when they are written, not at their date.
- **Failed payments in the daily report** are counted on the day the row was recorded.
- **`livemode` is not checked.** A live event delivered to a test configuration would be signed with a different secret and rejected, but nothing refuses it by its flag.
- **The included credit rule is this module's own** (the plan's credits in proportion to the share of the price paid, rounded down); Stripe has no such concept.
- **Plans are loaded by the table's owner.** The request role can only read them; there is no admin screen.
