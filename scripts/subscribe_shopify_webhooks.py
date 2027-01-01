"""Ask a Shopify store to send the hub its webhooks. Safe to run again: only the missing topics are added.

    SHOPIFY_ADMIN_TOKEN=... python scripts/subscribe_shopify_webhooks.py --shop example.myshopify.com --url https://hub.example.com/api/webhooks/shopify

Instead of the token, SHOPIFY_CLIENT_ID and SHOPIFY_CLIENT_SECRET of a Dev Dashboard app, or SHOPIFY_TOKEN_FILE, make one for the run.

The two fulfillment topics carry tracking numbers to the shipment flow and need the app's read_fulfillments scope; a store that refuses them says so and keeps the rest.

The token must belong to the app whose client secret the hub holds as SHOPIFY_WEBHOOK_SECRET: Shopify seals each delivery with the secret of the app that subscribed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors import env_access, shopify_access  # noqa: E402
from app.connectors.base import ConnectorError  # noqa: E402

API = "2025-07"
TOPICS = ("ORDERS_CREATE", "ORDERS_PAID", "ORDERS_UPDATED", "ORDERS_EDITED", "ORDERS_CANCELLED", "ORDERS_DELETE", "REFUNDS_CREATE", "APP_UNINSTALLED",
          "FULFILLMENTS_CREATE", "FULFILLMENTS_UPDATE")
LIST = "{ webhookSubscriptions(first: 100) { nodes { topic endpoint { ... on WebhookHttpEndpoint { callbackUrl } } } } }"
CREATE = """mutation($topic: WebhookSubscriptionTopic!, $url: URL!) {
  webhookSubscriptionCreate(topic: $topic, webhookSubscription: {callbackUrl: $url, format: JSON}) { userErrors { message } webhookSubscription { id } } }"""


def graphql(shop: str, token: str):
    def call(query: str, variables: dict | None = None) -> dict:
        req = urllib.request.Request(f"https://{shop}/admin/api/{API}/graphql.json", data=json.dumps({"query": query, "variables": variables or {}}).encode(),
                                     headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as response:
            body = json.loads(response.read())
        if body.get("errors"):
            raise RuntimeError("Shopify refused: %s" % json.dumps(body["errors"])[:300])
        return body["data"]

    return call


def subscribe(call, url: str, topics=TOPICS) -> dict:
    """{"added": [...], "already": [...], "refused": {topic: why}}. One refused topic does not stop the others."""
    have = {n["topic"] for n in call(LIST)["webhookSubscriptions"]["nodes"] if (n.get("endpoint") or {}).get("callbackUrl") == url}
    result: dict = {"added": [], "already": [], "refused": {}}
    for topic in topics:
        if topic in have:
            result["already"].append(topic)
            continue
        try:
            errors = call(CREATE, {"topic": topic, "url": url})["webhookSubscriptionCreate"]["userErrors"]
        except RuntimeError as exc:
            errors = [{"message": str(exc)}]
        if errors:
            result["refused"][topic] = "; ".join(e["message"] for e in errors)
        else:
            result["added"].append(topic)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--shop", required=True)
    parser.add_argument("--url", required=True)
    args = parser.parse_args(argv)
    try:
        renewing = shopify_access.from_env(args.shop)
        token = asyncio.run(renewing.access()) if renewing else os.environ.get("SHOPIFY_ADMIN_TOKEN")
    except (ValueError, ConnectorError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    if not token:
        print("set SHOPIFY_ADMIN_TOKEN, or %s" % env_access.ways(shopify_access.SHOPIFY, "SHOPIFY"), file=sys.stderr)
        return 2
    result = subscribe(graphql(args.shop, token), args.url)
    print(json.dumps(result, indent=2))
    return 1 if result["refused"] else 0


if __name__ == "__main__":
    sys.exit(main())
