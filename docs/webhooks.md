# Shopify webhooks: orders arrive by themselves, and a sale is traced to the ad that brought it

## What happens to a paid order

1. Shopify posts it to `POST /api/webhooks/shopify`. The `X-Shopify-Hmac-Sha256` header over the raw body is the only credential; a repeat delivery id is dropped.
2. The store's connection is marked due, and the clock inside the server reads Shopify again. The sync is the only writer of the figures, so a repeat or an out of order delivery cannot count a sale twice.
3. For `orders/paid`, the sale is stored as a `purchase` event for the visitor who made it, so `/api/events/attribution` and `/api/events/revenue` credit the channel they arrived through.
4. The sale is reported to Meta's Conversions API with the visitor's Facebook click (`fbc`) when there is one. A visitor who said No on the store's banner is not reported.
5. `GET /api/webhooks/deliveries` lists what arrived and what became of each report.

## Set it up

| Variable | What it is |
|---|---|
| `SHOPIFY_WEBHOOK_SECRET` | the Shopify app's client secret |
| `SYNC_CLOCK` | `1` runs the schedule inside the server |
| `TICK_SECRET` | shared with the outside timer that calls `POST /api/webhooks/tick` |
| `CLOCK_URL` | the outside timer's address, so that a queued social post is told to it |
| `META_CAPI_TOKEN`, `META_DATASET_ID` | switch the Meta report on |
| `META_TEST_EVENT_CODE` | send to Events Manager's test view; without it, `META_CAPI_LIVE=1` is required |
| `EVENTS_ALLOWED_ORIGINS` | the store's address, for the tracking script |

Subscribe the topics with `python scripts/subscribe_shopify_webhooks.py`. A free host sleeps when idle, so `deploy/clock-worker` is a Cloudflare worker that calls the tick route every six hours from a Durable Object alarm, which costs none of the account's cron triggers. Deploy it with `npx wrangler deploy`, set `TICK_SECRET`, then open the worker's address once to arm the alarm.

## Scheduled posts go out on time

The six hours are only the longest the clock waits. When a social post is due sooner, the alarm is set for that time:

- queueing a post for later sends `{"at": "<time>"}` to the worker at `CLOCK_URL`, with `TICK_SECRET` as the bearer token;
- every tick's answer carries `next_due`, the time of the next waiting post, so a message the worker missed is picked up at the next tick;
- a tick that fails while a post is waiting is asked again after five minutes.

Inside the server, due posts are looked for beside the syncs and the other timed work, never after them, so a vendor that is slow to answer there does not hold a post back.

Without `CLOCK_URL` a post queued between two ticks waits for the next one. A host that was asleep takes about a minute to wake, so such a post goes out that much after its time.

The dashboard lists the last fifty messages under Store messages, with what became of each sale report (`GET /api/webhooks/deliveries`).

## The store side

The theme renders `hub-events` (the snippet lives in [shopify-theme-lab](https://github.com/Exalt24/shopify-theme-lab/blob/main/snippets/hub-events.liquid)). It asks for consent, loads `/api/events/sdk.js`, and writes the visitor's id to the cart attributes and to the product form's line item properties. Both are needed: "Buy it now" skips the cart and keeps only the properties.

## Checked on a development store

A Facebook tagged link, consent Yes, a checkout on Shopify's test gateway, by both "Check out" and "Buy it now": the paid webhook arrived, the sale was credited to paid social, and Meta accepted it in test mode.

## Limits

- A visitor who never answers the banner, or who buys on another device, reads as unattributed.
- The clock reads a connection hourly and after a webhook; after 8 failures in a row it pauses and says why.
- The checkout custom pixel (`pixels/checkout-completed.js`) sends the same event id, so Meta counts the pair once when both are installed. It is not installed on the development store.
