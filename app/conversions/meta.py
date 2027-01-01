"""A paid Shopify order, reported to Meta's Conversions API from the server.

The event id is `purchase.<order id>`, the same as the store's checkout pixel sends, and Meta counts the sale once. Email and phone leave only as SHA-256 of the
normalised value, which is what Meta asks for. Nothing here writes the customer's details to a log. The event as built (hashes, not the email or phone) is held
on the delivery's row only until Meta takes it, so that a failed report can be sent again (app/conversions/resend.py).

CONFIGURATION: META_CAPI_TOKEN and META_DATASET_ID switch it on. META_TEST_EVENT_CODE sends into Events Manager's test view; without one, META_CAPI_LIVE=1 is
required, so a hub set up for a trial never reports into a real account by accident.
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import httpx

GRAPH = "https://graph.facebook.com/v21.0"


class ConversionSkipped(Exception):
    """There is nothing to send, and this says why."""


class ConversionFailed(Exception):
    """Meta did not take the event. The text never holds the token."""


def _hashed(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def purchase_event(order: dict, fbc: str | None = None) -> dict:
    """The CAPI event for an order as Shopify's webhook carries it."""
    order_id = order.get("id")
    if not order_id:
        raise ConversionSkipped("the order has no id")
    if order.get("test") and not os.environ.get("META_TEST_EVENT_CODE"):
        raise ConversionSkipped("a test order is not reported as a real sale")
    email = str(order.get("email") or order.get("contact_email") or "").strip().lower()
    phone = re.sub(r"\D", "", str(order.get("phone") or (order.get("customer") or {}).get("phone") or "")).lstrip("0")
    user = {}
    if email:
        user["em"] = [_hashed(email)]
    if len(phone) >= 7:
        user["ph"] = [_hashed(phone)]
    client = order.get("client_details") or {}
    if client.get("user_agent"):
        user["client_user_agent"] = str(client["user_agent"])
    if client.get("browser_ip"):
        user["client_ip_address"] = str(client["browser_ip"])
    if fbc:
        user["fbc"] = fbc                            # the ad click the visitor arrived through, which Meta matches unhashed
    if not user:
        raise ConversionSkipped("the order carries nothing Meta can match a person by")
    try:
        value = Decimal(str(order.get("total_price")))
    except InvalidOperation:
        raise ConversionSkipped("the order has no total") from None
    try:
        at = int(datetime.fromisoformat(str(order.get("processed_at") or order.get("created_at")).replace("Z", "+00:00")).timestamp())
    except ValueError:
        raise ConversionSkipped("the order has no time") from None
    event = {
        "event_name": "Purchase",
        "event_time": at,
        "event_id": f"purchase.{order_id}",          # the id shopify-theme-lab pixels/checkout-completed.js sends
        "action_source": "website",
        "user_data": user,
        "custom_data": {"currency": str(order.get("currency") or ""), "value": float(value), "order_id": str(order_id)},
    }
    if order.get("order_status_url"):
        event["event_source_url"] = str(order["order_status_url"]).split("?")[0]
    return event


def configured() -> bool:
    return bool(os.environ.get("META_CAPI_TOKEN") and os.environ.get("META_DATASET_ID"))


def ready() -> None:
    """Raise ConversionSkipped, with the reason, when this hub reports no sales."""
    if not configured():
        raise ConversionSkipped("no Meta dataset is set up here")
    if not os.environ.get("META_TEST_EVENT_CODE", "") and os.environ.get("META_CAPI_LIVE") != "1":
        raise ConversionSkipped("neither a test code nor live sending is switched on")


async def send_purchase(order: dict, client: httpx.AsyncClient | None = None, fbc: str | None = None) -> str:
    """Send one sale. Returns what happened in words; raises ConversionSkipped or ConversionFailed."""
    ready()
    return await send_event(purchase_event(order, fbc), client)


async def send_event(event: dict, client: httpx.AsyncClient | None = None) -> str:
    """Send one event already built. Returns what happened in words; raises ConversionSkipped or ConversionFailed."""
    ready()
    code = os.environ.get("META_TEST_EVENT_CODE", "")
    body: dict = {"data": [event]}
    if code:
        body["test_event_code"] = code
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        answer = await client.post(
            f"{os.environ.get('META_GRAPH_URL', GRAPH)}/{os.environ['META_DATASET_ID']}/events",
            json=body, headers={"Authorization": f"Bearer {os.environ['META_CAPI_TOKEN']}"},
        )
    except httpx.HTTPError:
        raise ConversionFailed("Meta could not be reached") from None
    finally:
        if own:
            await client.aclose()
    try:
        parsed = answer.json()
    except ValueError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    if answer.status_code // 100 != 2 or not parsed.get("events_received"):
        error = parsed.get("error") or {}
        raise ConversionFailed(f"Meta answered {answer.status_code}, code {error.get('code')}")
    return "Meta accepted it in test mode" if code else "Meta accepted it"
