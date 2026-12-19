# Commerce and ERP sources

What the Amazon Selling Partner API and Odoo connectors (`app/connectors/amazon_sp_api.py`, `odoo.py`) and their stand-in servers (`amazon_sp_api_fake.py`, `odoo_fake.py`) were written from. The pages were fetched on 2026-12-05 and saved in [vendor-contract/](vendor-contract/) so a quote under a fact can be checked against the saved copy. A fact the pages did not give is marked UNVERIFIED here and in the code.

**Amazon.** No seller account is held and none was used: the connector has only run against its stand-in. **Odoo.** The connector has run against the stand-in and against a real Odoo 19 Community server in Docker ([the record](test-runs/2026-12-05-odoo-live.txt)). The real server showed five behaviours the saved page does not state, listed at the end.

## Amazon Selling Partner API

**Authorization.** Saved page: [amazon-sp-api-connect.md](vendor-contract/amazon-sp-api-connect.md) (https://developer-docs.amazon.com/sp-api/docs/connecting-to-the-selling-partner-api).
"A Login with Amazon (LWA) access token authorizes your application to take certain actions on behalf of a selling partner. An LWA access token expires one hour after it is issued." The connector posts `grant_type=refresh_token`, `refresh_token`, `client_id` and `client_secret` as a form to `https://api.amazon.com/auth/o2/token` and reads `access_token`, `token_type` (must be bearer), `expires_in` and the 2,048 byte limit on the token. It keeps the token until a minute before it ends.
The request carries `x-amz-access-token`, `x-amz-date` and a `user-agent` that names the application and its language ("You must include a `user-agent` header in every request to the SP-API"). No AWS signature is built: the page lists no signing step and its own example says "with a URI and headers but no signing information". The Restricted Data Token route for personal data is not used, because the order fields read hold none.
UNVERIFIED: the exact LWA error body for a revoked refresh token. The connector reads any 400, 401 or 403 from the LWA server as "credentials refused" and never reads the body.

**Endpoints.** Saved page: [amazon-sp-api-endpoints.md](vendor-contract/amazon-sp-api-endpoints.md). North America `https://sellingpartnerapi-na.amazon.com`, Europe `-eu`, Far East `-fe`. The connector's `region` picks one.

**getOrders.** Saved extract of the OpenAPI model: [amazon-orders-v0-getorders.json](vendor-contract/amazon-orders-v0-getorders.json) (https://github.com/amzn/selling-partner-api-models, `ordersV0.json`; the old docs repo says "This content has been migrated" to https://developer-docs.amazon.com/sp-api/docs/orders-api-v0-reference).
`GET /orders/v0/orders`. `MarketplaceIds` is required. "Either the `CreatedAfter` parameter or the `LastUpdatedAfter` parameter is required." "`CreatedBefore` is optional when `CreatedAfter` is set. If specified, `CreatedBefore` must be equal to or after the `CreatedAfter` date and at least two minutes before current time." Both are inclusive: "created after (or at)" and "created before (or at)", so the connector drops an order placed at exactly the window's end midnight and refuses a window that ends less than two minutes ago.
"`MaxResultsPerPage` ... Value must be 1 - 100. Default 100." `NextToken` is "A string token returned in the response of your previous request", and "`NextToken` doesn't affect any filters that you include in your request; it only impacts the pagination". The connector sends the same filters again with each `NextToken`. UNVERIFIED: whether Amazon requires them again or ignores them.
The answer is `{"payload": {"Orders": [...], "NextToken": ...}}`. `AmazonOrderId`, `LastUpdateDate`, `OrderStatus` and `PurchaseDate` are required on an order; `OrderTotal` is not, and has `CurrencyCode` ("ISO 4217") and `Amount` as strings. `OrderStatus` is one of Pending, Unshipped, PartiallyShipped, Shipped, Canceled, Unfulfillable, InvoiceUnconfirmed, PendingAvailability. The connector counts an order that is not Canceled and adds its `OrderTotal` to the day's revenue; a pending order has none until it is authorized, so it counts as an order and adds nothing until a later sync restates the day.
UNVERIFIED: that the day of `PurchaseDate` is its UTC day (the page says only "The date when the order was created" and ISO 8601). The connector cuts days in UTC and an order dated with another offset is moved to its UTC day.

**The limit.** Saved page: [amazon-sp-api-usage-plans.md](vendor-contract/amazon-sp-api-usage-plans.md). getOrders has "Rate (requests per second) 0.0167, Burst 20", which is one request a minute once the burst is spent. "A 429 is a retry-able status code. You can try again, but repeated throttled requests require a back-off strategy. Use the `x-amzn-RateLimit-Limit` response header, when available". The page gives no `Retry-After` for a 429, so the connector uses the header when it is there and 60 seconds otherwise, which is longer than its retry cap and is handed to the runner. It keeps `x-amzn-RateLimit-Limit` for the runner to read.

**Errors.** getOrders documents 400, 403, 404, 429, 500 and 503. "403: Indicates access to the resource is forbidden. Possible reasons include Access Denied, Unauthorized, Expired Token, or Invalid Signature." One status for both an expired token and no access means the connector tells them apart by the error `code`. UNVERIFIED: the codes themselves. The connector reads `Unauthorized`, `InvalidToken` and anything holding "expired" as an expired token, and any other 403 as no access.

## Odoo

**The API.** Saved page: [odoo-external-json-2-api.rst](vendor-contract/odoo-external-json-2-api.rst) (https://github.com/odoo/documentation, `content/developer/reference/external_api.rst`, version 19.0).
"Post a JSON object at the `/json/2/<model>/<method>` URL." Headers: "Authorization: Required, `bearer` followed by an API key", "Content-Type: Required, `application/json`", "X-Odoo-Database: Optional", "User-Agent: Recommended". The body holds the method's parameters; "`ids`: An array of record ids on which to execute the method. Empty or omitted when calling an `@api.model`-decorated method."
"In case of success, a 200 status with the JSON-serialized return value of the called method in the body." "In case of error, a 4xx/5xx status with a JSON-serialized error object in the body" with `name`, `message`, `arguments`, `context` and `debug` (a traceback). The connector reads only `name`, because `debug` holds server paths.
"All operations are validated against the access rights, record rules and field accesses of the user", and for an integration the page recommends "dedicated bot users" with the minimum permissions. `verify()` counts sales orders, so a user who cannot read them fails at connect time.
"It is not possible to create keys that last for more than three months", so a 401 is read as "make a new key", not as something to retry.
"Access to data via the external API is only available on Custom Odoo pricing plans." Odoo Online on another plan would answer differently; a self hosted Community server serves it, which is what the live run used.

**The query.** `sale.order` `search_read` takes `domain`, `fields`, `order`, `limit` and `offset` (the ORM methods the page's examples call; `search_read` is shown in its first request example). The connector asks for `state in [sale, done]`, `date_order >= start 00:00:00` and `date_order < end 00:00:00`, ordered `date_order, id`, 1,000 at a time. The page gives no maximum `limit`, so 1,000 is the connector's own page size.

**What the real server showed (docs/test-runs/2026-12-05-odoo-live.txt).** Odoo 19.0 (build 20261203) Community in Docker with `sale_management`:
- a bad domain (an unknown field or an unreadable date) is HTTP 500 with `name` `builtins.ValueError`, not a 4xx. The connector does not retry it;
- an unknown database is HTTP 404 with an HTML page, and a request without a JSON content type is HTTP 415 with an HTML page;
- an unknown model or method is HTTP 404 `werkzeug.exceptions.NotFound`, and a wrong or missing key is HTTP 401 `werkzeug.exceptions.Unauthorized`;
- Odoo 19 has no `done` state on a sales order: a locked order stays in `sale`. The connector still asks for both so an older server works;
- a confirmation stamps `date_order` with the time it happens. `amount_total` is a JSON number, `currency_id` is `[1, "USD"]` and `date_order` is `YYYY-MM-DD HH:MM:SS` in UTC.

## Odoo Inventory (warehouses and stock)

`scripts/odoo_stock_check.py` reads the warehouse side of Odoo through the same JSON-2 API, on a real Odoo 19 Community server with the Inventory app installed (`-i sale_management,stock`). It is a script, not a connector in the hub's sync: nothing it reads is stored in the hub's tables. It writes its own data (a second warehouse, three storable products, a counted quantity for each product in each warehouse, applied as an inventory adjustment with `stock.quant` `action_apply_inventory`) and reads the stock back three ways that must agree with the plan: the quants (`stock.quant` rows per product and location), `qty_available` on the product asked once per warehouse with `context.warehouse_id`, and the done stock moves into and out of each warehouse's stock location. A wrong key is checked to be HTTP 401, not empty stock. 14 checks pass; after one quantity was edited by hand through the API, a read only run fails three ([the record](test-runs/2026-12-19-odoo-stock-live.txt)). Built from Odoo's saved API page and the models' own field names read from the server; the Inventory models' fields were not saved from the documentation, so that part is read from the live server rather than quoted. Run it yourself with the same Docker steps below, adding `stock` to the `-i` list.

## What the stand-ins invent

Everything not quoted above: the text of error messages, the request ids, the shape of a `NextToken` (`tok:<offset>`), the token's name (`Atza|stand-in-n`), the order in which Amazon returns orders (by purchase date then id) and that the Amazon stand-in requires `MarketplaceIds` and `CreatedAfter` on every page.

## Run the Odoo check yourself

```
docker network create odoo-proof
docker run -d --name odoo-proof-db --network odoo-proof -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:17
docker run --rm --network odoo-proof -e HOST=odoo-proof-db -e USER=odoo -e PASSWORD=odoo odoo:19.0 odoo -d proof -i sale_management --without-demo --stop-after-init
docker run -d --name odoo-proof-app --network odoo-proof -p 127.0.0.1:18069:8069 -e HOST=odoo-proof-db -e USER=odoo -e PASSWORD=odoo odoo:19.0 odoo -d proof --db-filter='^proof$'
# a key for the admin user, made inside the container (it prints once):
#   odoo shell -d proof --db_host odoo-proof-db --db_user odoo --db_password odoo --no-http   with:
#   print(env['res.users.apikeys'].with_user(env.ref('base.user_admin'))._generate(None, 'proof', datetime.now() + timedelta(days=1)))
ODOO_BASE_URL=http://127.0.0.1:18069 ODOO_DATABASE=proof ODOO_API_KEY=<the key> python scripts/odoo_live_check.py
```
