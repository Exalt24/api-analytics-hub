# Marketplace field mapping

How Shopee, Lazada and TikTok Shop name the same facts, and what each connector turns them into. Every cell comes from the saved pages in [vendor-contract/](vendor-contract/) (the page for each is named in [MARKETPLACE_SOURCES.md](MARKETPLACE_SOURCES.md)); a cell marked UNVERIFIED is the connector's own reading.

All three write the same daily figures for the UTC day an order was created: `orders`, `cancelled_orders`, `units_sold`, `gross_sales`, and, where the answer carries them, `refunds` and `net_sales` (gross less refunds). `gross_sales`, `refunds` and `net_sales` are money in minor units of the order's own currency; the other three are counts. [Migration 031](../migrations/031_marketplace_metrics.sql) adds the two keys that did not exist, `cancelled_orders` and `units_sold`.

## Where the three differ

| | Shopee | Lazada | TikTok Shop |
|---|---|---|---|
| Order time | `create_time`, Unix seconds | `created_at`, ISO 8601 with an offset (`2018-02-09T22:44:30+08:00`) | `create_time`, Unix seconds |
| Day the connector uses | UTC day of `create_time` | UTC day of `created_at` after converting its offset | UTC day of `create_time` |
| Window filter | `time_from` to `time_to` in seconds, at most 15 days apart, sent as `[midnight, next midnight - 1 s]` | `created_after` and `created_before`, both "or on", sent as `[midnight, next midnight - 1 s]` | `create_time_ge` ("on or after") and `create_time_lt` ("before"), sent as `[midnight, next midnight)` |
| Longest window per call | 15 days, so the connector cuts longer windows into pieces | not stated | not stated |
| Paging | `cursor`, `more` and `next_cursor`, `page_size` 1 to 100 | `offset` and `limit` (at most 100), stop at `countTotal` | `page_token` and `next_page_token`, `page_size` 1 to 100, `total_count` checked against the orders read |
| Where the money is | `total_amount` on the order detail, only when asked for in `response_optional_fields` | `paid_price` on each item row, as a string | `payment.total_amount` on the order ("Buyer paid total amount") |
| Currency | `currency` on the order, "three-digit code ... for which the order was paid" | `currency` on each item row (the order holds none) | `payment.currency` on the order |
| Amount type | JSON number; the connector reads it as a decimal, never a float | string such as `"89.10"` | string |
| Units | sum of `model_quantity_purchased` | one item row per unit | one line item per unit (the overview's example lists `1x ... (item 1)`), UNVERIFIED for quantity |
| Refunds | `returned_qty` times `model_discounted_price` of each item | `paid_price` of an item with status `returned` or `shipped_back_success` | not written: the saved pages carry no refunded amount |
| Detail call | `get_order_detail`, 50 order numbers at a time | `/orders/items/get`, "No more than 50 at a time" | none: the list carries the lines |
| Auth | HMAC-SHA256 hex lowercase over `partner_id + path + timestamp (+ access_token + shop_id)` | HMAC-SHA256 hex uppercase over the path and the sorted parameters | HMAC-SHA256 hex lowercase over secret, path, sorted query, body and secret; token in a header |
| Timestamp rule | seconds, valid 5 minutes | milliseconds, within 7200 s of UTC | seconds, from 5 minutes before to 30 seconds after |
| Access token life | 4 hours | `expires_in` seconds in the refresh answer | about 7 days, an absolute Unix time in the answer |
| Refresh token | 30 days, single use, a new one with every refresh | a new one with every refresh | a new one with every refresh |

## Status vocabularies

| Meaning for the figures | Shopee `order_status` | Lazada item `status` | TikTok Shop order `status` |
|---|---|---|---|
| Not yet a sale: left out of every figure | `UNPAID` | `unpaid` (an order whose items are all unpaid) | `UNPAID` |
| Cancelled: counted in `cancelled_orders` only | `CANCELLED` | `canceled` (an order whose items are all cancelled; a cancelled item on another order is dropped from that order's units and money) | `CANCELLED`; on an order that is not cancelled, a line item whose `display_status` is `CANCELLED` is not a unit |
| A sale | `READY_TO_SHIP`, `PROCESSED`, `SHIPPED`, `COMPLETED`, `IN_CANCEL`, `INVOICE_PENDING` | every other item status, among them `pending`, `ready_to_ship`, `shipped`, `delivered` | `ON_HOLD`, `AWAITING_SHIPMENT`, `AWAITING_COLLECTION`, `PARTIALLY_SHIPPING`, `IN_TRANSIT`, `DELIVERED`, `COMPLETED` |
| Returned | a `returned_qty` above zero on an item | `returned` and `shipped_back_success` | not read |

`IN_CANCEL` (Shopee) means a cancellation is still being decided, so the order stays a sale until it reads `CANCELLED`; the next sync of the window restates it. This is the connector's own reading (UNVERIFIED).

## Currency

- Money is stored as an integer of minor units, rounded half up, with the currency beside it. Zero-decimal currencies (for example VND) are not multiplied.
- A window may hold one currency. Two currencies in one window are refused, because adding them would be meaningless. A shop that sells in one currency, which is how all three describe a shop, never meets this.
- The order total is what the buyer paid in the order's own currency. No conversion is made and no exchange rate is stored.
- A window with no priced order writes the three counts and no money, since a money point without a currency is refused by the contract.

## Timezone

- Shopee and TikTok Shop give Unix seconds, which have no zone; the day is the UTC day. Lazada gives an ISO time with its seller's offset, converted to UTC before the day is cut, so an order placed at `2026-10-02T07:59:59+08:00` belongs to 2026-10-01.
- A seller whose business day is not the UTC day sees an order near midnight on the neighbouring day. This is the same rule the Amazon connector uses, so the daily figures of different platforms line up.

## Paging and rate limits

- No connector resumes from a cursor: a day needs every order of that day, so each sync reads its whole window and a cursor passed in is refused. A run that stops is run again, and because the figures replace the day's points it does not double count.
- Each page, detail call and token refresh counts as an API call; a throttled call is waited for (the `Retry-After` header, else a bounded back-off) and counted in `throttle_waits`. A wait longer than the back-off cap is handed to the runner as a rate limit instead of being slept.
- An answer is judged by its body as well as its status where the platform puts errors in a 200 (Lazada's `code`, Shopee's `error`, TikTok Shop's `code`), including TikTok Shop's business code 36009002, which the page says to treat as throttling.
