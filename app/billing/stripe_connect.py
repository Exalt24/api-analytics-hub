"""Stripe Connect for a marketplace: a provider (a groomer, a vet, a sitter) is paid out of what a customer pays the platform. The official `stripe` SDK, in integer minor units,
with an idempotency key on every call that moves money. It sits beside stripe_sdk.py and reuses its error translation, so a card decline, a 429 and an unknown outcome mean here what
they mean there.

THE MONEY SPLIT is integer arithmetic only. `split(amount, fee_bp)` takes the platform fee as basis points of the charge, rounded DOWN to whole minor units (the same rule as
commissions.py), and the provider keeps the rest, so the two parts always add up to the charge and nobody is ever paid a fraction.

THE TWO CHARGE SHAPES, because they pay out differently:
  - A DESTINATION CHARGE (`create_destination_charge`): one PaymentIntent on the platform with `transfer_data[destination]` and `application_fee_amount`. Stripe moves the provider's
    share to the connected account by itself when the charge succeeds. Right for one customer paying one provider.
  - SEPARATE CHARGES AND TRANSFERS (`create_transfer`): the platform takes the payment first and sends money to a provider later, tied to the charge by `source_transaction` or to
    a group of charges by `transfer_group`. Right when a booking is paid now and the provider is paid after the visit, or one payment is shared among several providers.

THE ACCOUNT LIFECYCLE: `create_connected_account` makes an Express account (the platform is not the one that verifies identity), `create_account_link` returns the hosted onboarding
page, and `payouts_enabled` on the retrieved account says whether the provider can be paid out yet. A transfer to an account that cannot receive one is refused by Stripe, and that
refusal comes back here as RequestRejected, never retried.

WHAT IT WAS RUN AGAINST. stripe-mock (Stripe's own local mock server): every request below is checked against Stripe's OpenAPI spec, and a misnamed or mistyped parameter is refused.
It keeps no state and sends no webhooks, so the payout and transfer events are classified from the object shapes on Stripe's documentation pages (docs/vendor-contract/stripe/),
never from a live account. No Stripe account or key exists for this project and nothing here has reached api.stripe.com.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import stripe

from .stripe_sdk import _replayed, _translate


def _key(idempotency_key: str) -> None:
    if not 0 < len(idempotency_key) <= 255:
        raise ValueError("an idempotency key is 1 to 255 characters")


def _amount(amount_minor: int) -> None:
    if not isinstance(amount_minor, int) or isinstance(amount_minor, bool) or amount_minor <= 0:
        raise ValueError("an amount is a positive integer in minor units, got %r" % (amount_minor,))


def split(amount_minor: int, fee_bp: int) -> tuple[int, int]:
    """(platform fee, provider share) of a charge. The fee is `fee_bp` basis points (100 = 1%) rounded down, the provider keeps the rest, and the two add up to the charge."""
    _amount(amount_minor)
    if not isinstance(fee_bp, int) or isinstance(fee_bp, bool) or not 0 <= fee_bp <= 10000:
        raise ValueError("a fee is 0 to 10000 basis points, got %r" % (fee_bp,))
    fee = amount_minor * fee_bp // 10000
    return fee, amount_minor - fee


@dataclass(frozen=True)
class ConnectedAccount:
    id: str
    charges_enabled: bool
    payouts_enabled: bool
    details_submitted: bool
    replayed: bool = False


@dataclass(frozen=True)
class AccountLink:
    url: str
    expires_at: int


@dataclass(frozen=True)
class DestinationCharge:
    id: str
    amount: int
    currency: str
    status: str
    destination: str
    application_fee_amount: int
    replayed: bool = False


@dataclass(frozen=True)
class Transfer:
    id: str
    amount: int
    currency: str
    destination: str
    reversed: bool
    replayed: bool = False


@dataclass(frozen=True)
class Payout:
    id: str
    amount: int
    currency: str
    status: str
    replayed: bool = False


@dataclass(frozen=True)
class ConnectEvent:
    """What the platform does about a Connect webhook: `kind` is one of payout_paid, payout_failed, transfer_reversed, account_ready, account_restricted. `account` is the connected
    account the event is about (the `account` field of the event, or the object's own id for an account event)."""
    kind: str
    account: str | None
    object_id: str
    amount: int | None = None
    failure_code: str | None = None


def _account(obj: Any, replayed: bool = False) -> ConnectedAccount:
    return ConnectedAccount(obj.id, bool(obj.charges_enabled), bool(obj.payouts_enabled), bool(obj.details_submitted), replayed)


class StripeConnectProvider:
    """`api_key` is the platform's secret key, held by the SDK and never logged. `api_base` points the SDK at stripe-mock (http://127.0.0.1:12111)."""

    def __init__(self, api_key: str, *, api_base: str | None = None, max_network_retries: int = 2, http_client: stripe.HTTPClient | None = None):
        self._client = stripe.StripeClient(api_key, base_addresses={"api": api_base} if api_base else None, max_network_retries=max_network_retries, http_client=http_client)

    async def create_connected_account(self, *, email: str, country: str, metadata: dict[str, str], idempotency_key: str) -> ConnectedAccount:
        _key(idempotency_key)
        params: dict[str, Any] = {"type": "express", "country": country.upper(), "email": email, "metadata": metadata,
                                  "capabilities": {"card_payments": {"requested": True}, "transfers": {"requested": True}}}
        try:
            acct = await self._client.v1.accounts.create_async(params=params, options={"idempotency_key": idempotency_key})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return _account(acct, _replayed(acct))

    async def retrieve_account(self, account_id: str) -> ConnectedAccount:
        try:
            acct = await self._client.v1.accounts.retrieve_async(account_id)
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return _account(acct)

    async def create_account_link(self, *, account_id: str, refresh_url: str, return_url: str) -> AccountLink:
        """The hosted onboarding page. `refresh_url` is where Stripe sends a provider whose link expired, so it must mint a new link, never reuse this one."""
        try:
            link = await self._client.v1.account_links.create_async(params={"account": account_id, "refresh_url": refresh_url, "return_url": return_url, "type": "account_onboarding"})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return AccountLink(link.url, int(link.expires_at))

    async def create_destination_charge(self, *, amount_minor: int, currency: str, payment_method: str, destination: str, fee_bp: int, metadata: dict[str, str],
                                        idempotency_key: str) -> DestinationCharge:
        """Charge the customer on the platform and send the provider's share to `destination` (an `acct_...`). The fee is worked out here by `split`, never taken from a caller."""
        _key(idempotency_key)
        fee, _share = split(amount_minor, fee_bp)
        params: dict[str, Any] = {"amount": amount_minor, "currency": currency.lower(), "payment_method": payment_method, "confirm": True, "metadata": metadata,
                                  "automatic_payment_methods": {"enabled": True, "allow_redirects": "never"}, "transfer_data": {"destination": destination}}
        if fee:
            params["application_fee_amount"] = fee
        try:
            pi = await self._client.v1.payment_intents.create_async(params=params, options={"idempotency_key": idempotency_key})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return DestinationCharge(pi.id, int(pi.amount), (pi.currency or currency).upper(), pi.status or "", destination, fee, _replayed(pi))

    async def create_transfer(self, *, amount_minor: int, currency: str, destination: str, idempotency_key: str, source_transaction: str | None = None,
                              transfer_group: str | None = None, metadata: dict[str, str] | None = None) -> Transfer:
        """Pay a provider out of the platform's balance. `source_transaction` ties it to one charge (the transfer waits until that charge's funds are available); `transfer_group` ties
        it to a booking that has several charges or several providers."""
        _key(idempotency_key)
        _amount(amount_minor)
        params: dict[str, Any] = {"amount": amount_minor, "currency": currency.lower(), "destination": destination}
        if source_transaction:
            params["source_transaction"] = source_transaction
        if transfer_group:
            params["transfer_group"] = transfer_group
        if metadata:
            params["metadata"] = metadata
        try:
            tr = await self._client.v1.transfers.create_async(params=params, options={"idempotency_key": idempotency_key})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return Transfer(tr.id, int(tr.amount), (tr.currency or currency).upper(), tr.destination if isinstance(tr.destination, str) else destination, bool(tr.reversed), _replayed(tr))

    async def find_transfer(self, *, destination: str, payout_id: str, since: int) -> Transfer | None:
        """The transfer already made for a payout, or None. Stripe forgets an idempotency key after a day, so this is what says whether money has moved:
        the transfers to the account since `since` (unix seconds) are read a page at a time and matched on `metadata.payout_id`."""
        params: dict[str, Any] = {"destination": destination, "created": {"gte": since}, "limit": 100}
        while True:
            try:
                page = await self._client.v1.transfers.list_async(params=params)
            except stripe.StripeError as exc:
                raise _translate(exc) from exc
            for tr in page.data:
                if tr.metadata and "payout_id" in tr.metadata and tr.metadata["payout_id"] == payout_id:
                    return Transfer(tr.id, int(tr.amount), tr.currency.upper(), destination, bool(tr.reversed))
            if not page.has_more or not page.data:
                return None
            params["starting_after"] = page.data[-1].id

    async def reverse_transfer(self, *, transfer_id: str, amount_minor: int, idempotency_key: str) -> int:
        """Take money back from the provider (a refunded booking). Returns the reversed amount."""
        _key(idempotency_key)
        _amount(amount_minor)
        try:
            rev = await self._client.v1.transfers.reversals.create_async(transfer_id, params={"amount": amount_minor}, options={"idempotency_key": idempotency_key})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return int(rev.amount)

    async def create_payout(self, *, amount_minor: int, currency: str, account_id: str, idempotency_key: str) -> Payout:
        """Pay a connected account's own balance out to its bank. Sent with the `Stripe-Account` header, so it runs as that account."""
        _key(idempotency_key)
        _amount(amount_minor)
        try:
            po = await self._client.v1.payouts.create_async(params={"amount": amount_minor, "currency": currency.lower()},
                                                            options={"idempotency_key": idempotency_key, "stripe_account": account_id})
        except stripe.StripeError as exc:
            raise _translate(exc) from exc
        return Payout(po.id, int(po.amount), (po.currency or currency).upper(), po.status or "", _replayed(po))


def classify_event(event: dict[str, Any]) -> ConnectEvent | None:
    """A verified Connect event as the platform's own kind, or None for a type it does not act on. A `payout.failed` carries the bank's `failure_code`, which a person reads to fix the
    provider's bank details; a `transfer.reversed` means the money went back to the platform; `account.updated` is ready only when charges AND payouts are both enabled."""
    kind = event.get("type")
    obj = (event.get("data") or {}).get("object") or {}
    account = event.get("account")
    if kind == "payout.paid":
        return ConnectEvent("payout_paid", account, obj.get("id", ""), int(obj.get("amount", 0)))
    if kind == "payout.failed":
        return ConnectEvent("payout_failed", account, obj.get("id", ""), int(obj.get("amount", 0)), obj.get("failure_code") or "unknown")
    if kind == "transfer.reversed":
        return ConnectEvent("transfer_reversed", account, obj.get("id", ""), int(obj.get("amount_reversed", obj.get("amount", 0))))
    if kind == "account.updated":
        ready = bool(obj.get("charges_enabled")) and bool(obj.get("payouts_enabled"))
        return ConnectEvent("account_ready" if ready else "account_restricted", account or obj.get("id"), obj.get("id", ""))
    return None
