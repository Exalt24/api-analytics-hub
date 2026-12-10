# Marketplace sources

What the Shopee, Lazada and TikTok Shop connectors (`app/connectors/shopee.py`, `lazada.py`, `tiktok_shop.py`) and their stand-in servers (`shopee_fake.py`, `lazada_fake.py`, `tiktok_shop_fake.py`) were written from. The pages were read in a real Chromium browser on 2026-12-10 and saved in [vendor-contract/](vendor-contract/) so a quote under a fact can be checked against the saved copy. A fact the pages did not give is marked UNVERIFIED here and in the stand-in's docstring.

No Shopee partner app, Lazada app, TikTok Shop partner app or seller account is held and none was used. The connectors have only run against their stand-ins, which are written from these pages. How the three marketplaces name the same thing is in [MARKETPLACE_FIELD_MAPPING.md](MARKETPLACE_FIELD_MAPPING.md).

## Shopee Open Platform v2

Saved pages, all under [vendor-contract/shopee/](vendor-contract/shopee/): the OpenAPI overview (`..._OpenAPI_202_0_20Overview_module_87_type_2.txt`), `v2.order.get_order_list`, `v2.order.get_order_detail`, `v2.shop.get_shop_info` and `v2.public.refresh_access_token`.

**Signature.** HMAC-SHA256 keyed with the partner key, written as lowercase hex. The base string is `partner_id + api path + timestamp`, plus `access_token + shop_id` for a shop API, joined with no separator. `partner_id`, `timestamp` and `sign` go in the query, and a shop API adds `access_token` and `shop_id`. The timestamp is valid for 5 minutes. The connector builds the string in `sign()`; the stand-in computes it again on its own.

**Tokens.** "Each new access_token is a dynamic token that can be used multiple times. It expires after 4 hours." "Each refresh_token is valid for 30 days, and can only be used once", so the refresh answer holds a new pair and `expire_in` 14400. The connector keeps the new pair, hands it to `on_tokens`, and renews once when `error_auth` names the access token, then repeats the call once. The refresh is `POST /api/v2/auth/access_token/get` with a JSON body of `refresh_token`, `partner_id` and `shop_id`, signed with the public form of the base string.

**get_order_list.** `GET /api/v2/order/get_order_list`. `time_range_field` is `create_time` or `update_time`; "The maximum date range that may be specified with the time_from and time_to fields is 15 days"; `page_size` is 1 to 100 ("The limit of page_size if between 1 and 100"); `cursor` pages and the answer says `more` and `next_cursor`. The order status filter lists UNPAID, READY_TO_SHIP, PROCESSED, SHIPPED, COMPLETED, IN_CANCEL, CANCELLED and INVOICE_PENDING. The connector cuts a window into 15 day pieces and asks for `time_to` one second before the next piece starts.

**get_order_detail.** `order_sn_list` takes 1 to 50 numbers. `response_optional_fields` names `item_list`, `total_amount` and `pay_time`. The page says `currency` is "The three-digit code representing the currency unit for which the order was paid", `create_time` is a Unix time and `item_list` rows carry `model_quantity_purchased`, `model_discounted_price` ("If there is no discount, this value will be same as that of model_original_price") and `returned_qty`.

**get_shop_info.** The cheapest signed call; `verify()` reads `status` and refuses a BANNED or FROZEN shop.

UNVERIFIED, because the page was not retrievable or does not say:
- the rate limit and the common error list: the pages the connector guessed at returned a placeholder, so no figure from them is used (the files were deleted, not kept). A 429 is read by its status and `Retry-After`;
- the HTTP status of an error answer (the stand-in uses 403 for a refused token and 400 for a bad parameter), the exact messages, and the error names beyond `error_auth`, `error_permission`, `error_param`, `error_server` and `error_network`;
- whether `time_to` is inclusive. The connector sends `time_to` one second early so the answer does not depend on it;
- whether orders in the list come back in creation order. The connector does not depend on it;
- how a `refunds` figure should be read: the connector takes a returned item as `returned_qty` times `model_discounted_price`, which is its own reading of the two fields.

## Lazada Open Platform

Saved pages, all under [vendor-contract/lazada/](vendor-contract/lazada/): the guide pages `docId_108065` to `docId_108069` (environments and hosts, system parameters, the signature, the call flow), and the API pages `/orders/get`, `/orders/items/get`, `/order/items/get`, `/auth/token/refresh` and `/seller/get`.

**Signature.** The system parameters are `app_key`, `timestamp` (milliseconds, "with less than 7200s difference from UTC time"), `sign_method` and `sign`, plus `access_token` on an API call. The signed string is the API path followed by every other parameter sorted by name as name and value with no separator, and the page's worked example (`/order/get`, with the example app secret printed there) gives `4190D32361CF...FAB4A`. The page's text says `hex(sha256(...))`, but its example hash only comes out as an uppercase HMAC-SHA256 keyed with the app secret, which was checked by computing it. [test_lazada_connector.py](../tests/test_lazada_connector.py) reproduces the example.

**/orders/get.** `GET`, offset paging: `offset` and `limit` ("The supported maximum number is 100"), `created_after` and `created_before` as ISO 8601 ("before or on" and "after or on"), `sort_by` `created_at` or `updated_at`, `sort_direction`. The answer is `data.orders`, `data.count` and `data.countTotal`, every number a string, and each order's `created_at` looks like `2018-02-09T22:44:30+08:00`. "Either UpdatedAfter or CreatedAfter is mandatory." The connector sends the window's last second as `created_before` and keeps an order only when its own `created_at`, taken to UTC, falls inside.

**/orders/items/get.** `order_ids` is a bracketed list, `[1,2]`, with "No more than 50 at a time". One row per unit with `status`, `paid_price` and `currency` (a string such as `"89.10"` and `"SGD"`). The order answer holds no currency, which is why the connector reads the items of every order. The item row's own `created_at` is a millisecond epoch string (`"1413786247000"`), unlike the order's ISO time, and is not used.

**Statuses.** The page lists `unpaid, pending, packed, canceled, ready_to_ship, delivered, returned, shipped, failed, topack, toship, lost, lost_by_3pl, damaged_by_3pl, failed_delivery, shipped_back, shipped_back_success, shipped_back_failed, package_scrapped`. The connector reads `canceled` as cancelled, `unpaid` as not yet a sale, and `returned` and `shipped_back_success` as returned items whose paid price is a refund. The mapping of the others is its own choice.

**/auth/token/refresh.** On the auth host `https://auth.lazada.com/rest`, with `app_key`, `timestamp`, `sign_method`, `sign` and `refresh_token`; the answer carries `access_token`, `refresh_token`, `expires_in` and `refresh_expires_in` in seconds.

**Hosts.** Production `https://api.lazada.sg/rest`, `.co.th`, `.com.my`, `.vn`, `.com.ph` and `.co.id`, one per venture; the connector's `country` picks one.

UNVERIFIED:
- the error codes for a bad signature, an unknown app key, a stale timestamp and a rate limit. The connector reads `IllegalAccessToken`, `IllegalRefreshToken`, `IncompleteSignature`, `InvalidSignature`, `InvalidAppKey`, `SellerNotVerified` and `ApiCallLimit` as its own best reading, and the stand-in uses `IncompleteSignature`, `InvalidAppKey`, `InvalidTimestamp` and `ApiCallLimit`;
- the figures of the rate limit, and whether a refresh spends the old refresh token (the stand-in assumes it does);
- whether `created_before` is inclusive in fact. The page says so, and the stand-in follows the page;
- whether `/orders/get` returns `countTotal` as the number of orders the filter matches (the stand-in does);
- the token lifetimes (the stand-in uses 7 days and 30 days).

## TikTok Shop Partner API

Saved pages, all under [vendor-contract/tiktok-shop/](vendor-contract/tiktok-shop/): authorization overview, sign your API request, common parameters, common errors, rate limits, regions and languages, the Order API overview and the order fulfillment guide, Get Order List 202309, Get Order Detail 202309, Get Authorized Shops 202309 and Search Products 202502, plus the four full response schemas (`...-response-schema.txt`), which the pages collapse and which were expanded in the browser before saving.

**Signature.** The signed string is the app secret, the path, every query parameter except `sign` and `access_token` sorted by name as name and value, the request body bytes ("unless the content type is multipart/form-data"), and the app secret again; the digest is HMAC-SHA256 keyed with the app secret, lowercase hex. For version 202309 and later the access token goes in the `x-tts-access-token` header and is not signed. The page's worked example (`/authorization/202309/shops`, with the example app secret printed there) gives `b596b73e0cc6...2dc8`, and the tests reproduce it. The timestamp is "within the range of 5 minutes before to 30 seconds beyond the current time".

**Tokens.** "Access tokens expire (default 7 days)". `GET https://auth.tiktok-shops.com/api/v2/token/refresh` with `app_key`, `app_secret`, `refresh_token` and `grant_type=refresh_token` in the query returns `access_token`, `access_token_expire_in` (an absolute Unix time), `refresh_token` and `refresh_token_expire_in`. The page puts the app secret in the URL, so the connector never puts a URL in an error message.

**Get Order List.** `POST /order/202309/orders/search` with `page_size`, `sort_field`, `sort_order`, `page_token` and `shop_cipher` in the query and `create_time_ge` and `create_time_lt` (Unix seconds) in the JSON body. The answer is `data.orders`, `data.next_page_token` and `data.total_count`. An order has `id`, `status`, `create_time`, `payment.currency`, `payment.total_amount` ("Buyer paid total amount") and `line_items`. Status values include UNPAID, ON_HOLD, AWAITING_SHIPMENT, AWAITING_COLLECTION, PARTIALLY_SHIPPING, IN_TRANSIT, DELIVERED, COMPLETED and CANCELLED. The Order API overview says "Each single item in a line is identified by its unique order line item id" and its example lists "1x Red Large T Shirt (item 1)" for each unit, so the connector counts the line items that are not CANCELLED as units.

**Get Authorized Shops and Search Products.** `GET /authorization/202309/shops` (no `shop_cipher`) lists `shops[].cipher`; `POST /product/202502/products/search` with `page_size` and `shop_cipher` is the product scope check. `verify()` makes both calls.

**Errors.** "36009004 is reused for multiple different request-validation failures. Do not use the numeric code alone for programmatic branching." The connector therefore reads 36009004 by its message: an access token header message is a refused token (renewed once), `signature` or `app_key` is a refused credential, `timestamp` is a clock problem. 105002 is an expired token, 106001 a bad signature, 106013 a missing `shop_cipher`. "If either HTTP status 429 or business code 36009002 appears, handle the response as a throttling event."

UNVERIFIED:
- refunds: the saved order pages carry no refunded amount, so the connector writes no `refunds` or `net_sales` for this platform;
- the number of units: the line items hold no quantity field, so each line item is one unit by the Order API overview's example. If a real answer differs, `units_sold` is the figure to check first;
- the HTTP status of an error answer (the stand-in uses 401 for an expired token and 200 for the rest), the page token's spelling, the order of the list, and the rate limit figures;
- whether a refresh spends the old refresh token, and the refresh token's life (the stand-in uses one year).

## What the stand-ins invent

Everything not quoted above: the text of error messages, request ids, the spelling of Shopee cursors (`"<offset>"`) and TikTok page tokens (`tok-<offset>`), the names of the issued tokens (`access-2`, `refresh-2`), the order in which each platform returns orders (by creation time then id), the order total and `item_list` of a Shopee order (a `Decimal` written as an exact JSON number), a Lazada order's `price` (always `0.00`; the connector reads items), and each platform's `shop` or `seller` answer. Each stand-in computes its own signature in its own code, enforces the time window of the saved page, and refuses a wrong secret, path, parameter, timestamp or token.

## Reproduce the run

```
python -m pytest tests/test_shopee_connector.py tests/test_lazada_connector.py tests/test_tiktok_shop_connector.py
python tests/mutation_check_marketplaces.py --check-targets
python tests/mutation_check_marketplaces.py --match shopee    # in a copy of the repo: it edits the source files and puts them back
```

The records of the 2026-12-10 runs are in [test-runs/](test-runs/) as `2026-12-10-marketplaces-*.txt`.
