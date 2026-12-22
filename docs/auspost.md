# Australia Post: parcel price and tracking

`app/orchestration/auspost.py` holds two clients, written from Australia Post's public developer documentation (pages saved in [vendor-contract/auspost](vendor-contract/auspost), read 2026-12-22) and tested against a stand-in server, `app/connectors/auspost_fake.py`.

| Client | Calls | Auth |
|---|---|---|
| `PostageClient` | domestic parcel `service.json` (services with a price each) and `calculate.json` (price of one service) | `auth-key` header |
| `TrackingClient` | `GET /shipping/v1/track`, 10 ids per call, one result per id | Basic auth and an `account-number` header |

```python
from app.orchestration.auspost import Parcel, PostageClient

quote = PostageClient(api_key).calculate(Parcel("2000", "3000", 22, 16, 7.7, 1.5), "AUS_PARCEL_REGULAR")
print(quote.total_cents)
```

## What it handles

- **Money** is read from the decimal string into integer cents; anything else is refused.
- **Bad key:** 401 or 403 raises `AuthError` after one request.
- **Rate limit:** tracking is limited to 10 calls a minute. A 429 waits 60 seconds and retries twice, then raises `RateLimitedError`.
- **Malformed reply:** a sign in page, cut off JSON or a missing field raises `MalformedReply`, so it is never read as "no services" or "no events".
- **Partial failure:** an unknown tracking id comes back with its own error beside the good ones.

## Call examples

```bash
python scripts/auspost_standin.py                                       # prints the variables to set, then serves
node examples/auspost/quote-and-track.mjs 7XX1000634011427              # JavaScript, Node 20 or newer
python examples/auspost/quote_and_track.py 7XX1000634011427             # Python
```

The keys belong on a server (a backend function, for example), never in browser code.

## Tests

```bash
python -m pytest tests/test_auspost_client.py -q     # 51 tests
python tests/mutation_check_auspost.py               # 18 deliberate breakages, 18 caught
```

## Limits

- Domestic parcels only: no letters, international, extra cover or signature options, labels or lodgement.
- The pages give no status or body for a wrong key and no PAC error body, so the stand-in's 401 and its error text are its own choice. Its prices are made up.
- Australia Post says the Shipping and Tracking API is for contract customers, and the Track Items page says the service is being updated, so read that page again before going live.
