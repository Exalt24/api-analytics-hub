# First party event tracking

The hub also collects its own events: a small browser SDK on a customer's site, a collector route in the API, one table per tenant behind row level security, and four reports on what was stored (attribution, funnel, churn and revenue per person). The other connectors read what a vendor already holds; this is the part a customer deploys on their own pages and, in a real engagement, the part that gets debugged on their site.

What is real and what is not: the collector, the table and the reports ran against Postgres as the request role, and the SDK was driven with Node's real `fetch` against a running collector (a run is in [test-runs/2026-12-12-events-tests.txt](test-runs/2026-12-12-events-tests.txt)). It has also been loaded into a real headless Chromium page on another origin, sending to a local collector: a send cut short by hiding the page, a backlog over 64 KB and a text cut through an emoji each ended with every event stored. No third party site sends to it. The browser's storage, `fetch`, `sendBeacon` and clock are fakes in the SDK's own tests.

## Putting it on a site

1. Make a write key for the tenant: an `api_key` row with the role `collector` (`app/api/auth.py`, `generate_key()`; only the SHA-256 hash is stored). The key goes in page source, so it can do exactly one thing: add events to its own tenant.
2. Set `EVENTS_ALLOWED_ORIGINS` on the hub to the site's origin (comma separated, or `*`). Without it the page can send but cannot read the status, and the SDK needs the status to know whether to retry.
3. Load `sdk/dist/hub-events.js` (an ES module, about 14 KB unminified, no dependencies) and call it once:

```html
<script type="module">
  import { init } from "/hub-events.js";
  const hub = init({ writeKey: "aah_...", endpoint: "https://hub.example.com/api/events" });
  // when the visitor accepts the site's consent banner:
  hub.setConsent("granted");
  hub.page();                                   // a page_view
  hub.track("add_to_cart", { sku: "sku-9" });
  hub.track("purchase", { order: "o-1" }, { valueMinor: 4999, currency: "USD" });
  hub.identify(userId);                         // after sign in: joins the anonymous events to the user
</script>
```

`npm run build` in `sdk/` writes `dist/hub-events.js` with Node's own type stripping, so there is no bundler to install. `npm test` runs the SDK's tests.

## What the SDK does, and why

| Behaviour | Reason |
|---|---|
| Nothing is stored or sent before `setConsent("granted")`; events tracked earlier are held in memory (50 at most) and sent on grant, dropped on deny | a consent banner is a promise; deny also erases the id and the queue |
| The visitor is a random id kept after consent, and the page path is sent without its query string or fragment | no fingerprint, and a URL with a token in it never leaves the page |
| `utm_source`, `utm_medium`, `utm_campaign` and `gclid`, `fbclid`, `ttclid`, `msclkid` are read from the landing URL and ride on the later events of the visit; an external referrer only fills an empty touch | the later pages have no query string, and a campaign link must not be overwritten by a bare referrer |
| Events are queued in storage and sent in batches of 50 as `text/plain` JSON with the key inside the body | a simple cross origin request needs no preflight, and `sendBeacon` cannot set a header |
| A failed send keeps the queue and retries after 2 s, 4 s and so on up to 60 s, with jitter; a 4xx other than 429 drops the batch | the event id makes a retry safe; a 4xx will never succeed |
| Timestamps rise by at least one millisecond per call | two calls in the same millisecond would otherwise sort at random and a funnel would read them backwards (found by running the SDK against the real collector) |
| A property whose key looks like personal data (email, phone, password, card, address, token, ...) is dropped before it is queued | the same list runs again on the server |
| A beacon on page hide removes nothing from the queue; the next send repeats the same ids | the browser says it took a beacon even when the phone is offline, and the collector stores each id once |
| It never throws into the page: a bad call returns `false` | a tracking library must not break a checkout |

## What the collector does (`POST /api/events`, `app/api/events.py`, `app/events/model.py`)

- The key resolves through the same `Authenticator` as every other route; the tenant comes from the key row and nowhere else, so a `tenant_id` in the body is ignored.
- Each event is checked on its own. The answer lists `stored`, `duplicates` and the index and reason of each refused event; a refused event never costs its neighbours their place. The SDK keeps a batch under 48,000 bytes and cuts long text between whole characters, and an event holding half a character or a NUL is refused on its own. 422 when every event was refused, 400 when the body is unusable (not JSON, no key, over 64 KB or 50 events), 401 for an unknown or revoked key, 403 for a key whose role may not send.
- A device whose clock is more than five minutes out is corrected first: the batch says when it was sent by that clock, and every time in it moves by the difference.
- Refused: an event time more than five minutes ahead of the server or older than 30 days, a non snake_case name, a nested or personal data property, a click id without its kind, a value that is not a whole number of minor units or has no currency.
- `(tenant_id, event_id)` is the primary key and the insert is `on conflict do nothing`, so a batch sent twice stores each event once and the second answer says `duplicates`.
- The channel (`paid_search`, `paid_social`, `email`, `organic_social`, `organic_search`, `referral`, `direct`, `other`) is worked out once at ingest from the click id, medium, source and referrer, and stored.
- The table is `migrations/032_tracked_events.sql`: row level security enabled and forced like every tenant table, check constraints that repeat the parser's rules (a script that writes straight to the table meets them too), and `select, insert` only for the request role.

## The reports (`app/events/analysis.py`, read with a viewer, operator or admin key)

- **People.** Every anonymous id ever seen next to a user id becomes that user, so a visitor's earlier anonymous events and later signed in ones are one person. A browser seen with two users belongs, for its unlabelled events, to the one seen first; an event that names its own user stays with that user.
- **Touches and attribution** (`GET /api/events/attribution?model=first_touch|last_touch|linear&days=7|30|90`). A touch is the start of a run of events with the same campaign values (a new one after 30 minutes of silence). A purchase is credited to the touches in the 30 days before it; `direct` touches are set aside when any other touch is in the window. Money is split in integer minor units by the largest remainder, so the credit always adds up to the purchase exactly. A purchase with no touch in the window is `unattributed`.
- **Funnel** (`GET /api/events/funnel?steps=page_view,signup,purchase`): people who reached each step in order, each later step within seven days of the first. Rates are in basis points.
- **Churn** (`GET /api/events/churn?inactive_days=30`): by first channel, people active on at least two different days and how many of them have been silent for `inactive_days`.
- **Revenue per person** (`GET /api/events/revenue`): by first channel and currency, the revenue and the revenue per person, halves rounded up.
- **Busy tenants.** One report reads at most 200,000 events. Past that the oldest in the window are left out, and the answer carries `only_newest_events` with the number read.

## Limits, stated

- Attribution is rule based and says which touch came before a sale. It is not a causal estimate: nothing here separates a customer an ad brought from one who would have come anyway, and a report should not be read as if it did.
- A report reads at most 200,000 events of the window. A busy tenant needs the aggregation moved into SQL first.
- Identity stitching joins on `identify()` only. There is no cross device match, no probabilistic match and no server to server import yet.
- The SDK keeps one anonymous id per browser profile. A visitor who clears storage becomes a new person.
- Events are never updated or deleted through the API. Erasing a person is an owner level statement, and there is no retention job.
- No ad platform upload (the click ids are stored so one could be built; `roofing-site-lab` has that part for Google and GA4 in its `packages/tracking`).

## Tests

Four files and one harness: `tests/test_events_model.py` (the ingest rules and the channel table, no database), `tests/test_events_analysis.py` (hand worked cases, then properties over 300 seeded worlds per model: the credit adds up, row order changes nothing, first and last touch agree with a plain oracle), `tests/test_events_api_db.py` (HTTP against Postgres as the request role: the write key reads nothing, sends nothing for another tenant, a resent batch counts once, the table refuses a bad shape on its own), `sdk/src/hub-events.test.ts` (consent, storage, retry and backoff, batches, the beacon), and `tests/mutation_check_events.py` (34 deliberate breakages, each caught by a test it names, [record](test-runs/2026-12-12-events-tests.txt)). The batch the SDK's test builds is `sdk/contract/sample_batch.json`, and the Python parser test reads that same file, so the two ends cannot drift apart without a suite going red.
