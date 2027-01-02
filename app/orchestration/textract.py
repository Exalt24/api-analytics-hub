"""A client for Amazon Textract's AnalyzeExpense, and a check that the figures it reads off a receipt add up before anyone saves them.

Written from the AWS documentation (the Textract API reference for AnalyzeExpense, the JSON 1.1 protocol and Signature Version 4, read 2026-12-19):
  * One POST to `https://textract.<region>.amazonaws.com/` with `X-Amz-Target: Textract.AnalyzeExpense`, `Content-Type: application/x-amz-json-1.1` and the body
    `{"Document": {"Bytes": "<base64>"}}`. The request is signed with Signature Version 4 for the service name `textract` (`Authorization: AWS4-HMAC-SHA256 Credential=..., SignedHeaders=...,
    Signature=...`, with `X-Amz-Date` and, for temporary credentials, `X-Amz-Security-Token`).
  * The answer is `ExpenseDocuments[]`, each with `SummaryFields[]` (`Type.Text` such as SUBTOTAL, TAX, DISCOUNT, TOTAL, and `ValueDetection.Text` with `.Confidence`) and `LineItemGroups[]`.
  * A throttle is a 400 with `__type` ending in ThrottlingException or ProvisionedThroughputExceededException; the SDK guidance is to retry with backoff.
UNVERIFIED here: the exact field types a given receipt layout yields (the reader invents a field it cannot place as OTHER), and the confidence figures. textract_fake.py is a stand-in, not Textract.

`reconcile()` exists because a reader that reports a figure is not a figure that is right: a receipt whose items less the discount plus the tax is not the total, or one whose separate "savings"
line repeats the discount that is already taken off, would otherwise be saved as read. It returns the problems and never repairs a number by itself.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import time
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

import httpx

from . import http
from .errors import ApiError, AuthError

SERVICE = "textract"
CONTENT_TYPE = "application/x-amz-json-1.1"
THROTTLES = ("ThrottlingException", "ProvisionedThroughputExceededException")


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign_v4(*, method: str, host: str, path: str, headers: dict[str, str], body: bytes, region: str, access_key: str, secret_key: str,
            amz_date: str, session_token: str | None = None) -> dict[str, str]:
    """The headers to add for Signature Version 4: `X-Amz-Date`, optionally `X-Amz-Security-Token`, and `Authorization`."""
    day = amz_date[:8]
    signed = {k.lower(): v.strip() for k, v in headers.items()}
    signed["host"], signed["x-amz-date"] = host, amz_date
    if session_token:
        signed["x-amz-security-token"] = session_token
    names = sorted(signed)
    canonical = "\n".join([method, path, "", "".join("%s:%s\n" % (n, signed[n]) for n in names), ";".join(names), hashlib.sha256(body).hexdigest()])
    scope = "%s/%s/%s/aws4_request" % (day, region, SERVICE)
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret_key).encode("utf-8"), day), region), SERVICE), "aws4_request")
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    out = {"X-Amz-Date": amz_date, "Authorization": "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (access_key, scope, ";".join(names), signature)}
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    return out


#: A currency written as letters before or after an amount. A lone P counts only right before the digits, as on a peso receipt.
_CODES = "USD|PHP|EUR|GBP|AUD|CAD|NZD|SGD|HKD|JPY|CNY|INR|IDR|MYR|THB|VND|KRW|CHF|SEK|NOK|DKK|ZAR|AED|SAR|BRL|MXN|PLN|NGN|KES"
_CURRENCY_WORD = re.compile(r"^(-?)(?:(?:%s|RM|Rs\.?)(?![A-Za-z])|P(?=\s*\d))\s*|\s*(?<![A-Za-z])(?:%s)$" % (_CODES, _CODES), re.IGNORECASE)


def _plain_number(printed: str) -> str:
    """A printed amount with a full stop for its decimals. "42,50" and "1.234,50" are read as printed in much of the world; taking their commas out would make them a
    hundred times too large. A comma that is neither a thousands mark nor a decimal one is left in, so the figure is skipped."""
    text = re.sub(r"(?<![A-Za-z])(?:US|AU|CA|NZ|HK|SG|NT|A|C|S|R)\$", "", printed)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Sc").strip()
    text = _CURRENCY_WORD.sub(r"\1", text).strip()
    # "5.00-" and "(5.00)" are how many receipts print a deduction
    marked = re.fullmatch(r"\((.+)\)|(.+?)-", text)
    if marked:
        text = "-" + _CURRENCY_WORD.sub(r"\1", (marked.group(1) or marked.group(2)).strip()).strip().lstrip("-")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d*)?", text):
        return text.replace(",", "")
    if re.fullmatch(r"-?(\d+|\d{1,3}(\.\d{3})+),\d{1,2}", text):
        return text.replace(".", "").replace(",", ".")
    return text


#: The refusals AWS documents for AnalyzeExpense that are about the file sent. Any other is about the account, the key or the service.
DOCUMENT_ERRORS = ("BadDocumentException", "DocumentTooLargeException", "UnsupportedDocumentException", "InvalidParameterException", "ValidationException")
#: A key or a signature AWS does not take, or no longer does.
KEY_ERRORS = ("SignatureDoesNotMatch", "UnrecognizedClientException", "InvalidSignatureException", "IncompleteSignature", "InvalidClientTokenId", "ExpiredToken")
#: An account that may not make the call, in the words a person is given.
ACCOUNT_ERRORS = {
    "AccessDeniedException": "access denied: the key needs the permission textract:AnalyzeExpense",
    "SubscriptionRequiredException": "access denied: this AWS account is not signed up for Textract",
    "OptInRequired": "access denied: this AWS account is not signed up for Textract",
}


class UnreadableDocument(ApiError):
    """AWS refused this file: another one may well be read."""


class TextractClient:
    def __init__(self, *, access_key: str, secret_key: str, region: str = "us-east-1", session_token: str | None = None, endpoint: str | None = None,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep, now: Callable[[], dt.datetime] | None = None,
                 max_retries: int = 4, max_wait: float = 20.0, timeout: float = 30.0):
        if not (access_key and secret_key):
            raise ValueError("an access key and a secret key are required")
        self._ak, self._sk, self._token, self.region = access_key, secret_key, session_token, region
        self._endpoint = (endpoint or "https://textract.%s.amazonaws.com" % region).rstrip("/")
        self._host = self._endpoint.split("//", 1)[1]
        self._client = httpx.Client(transport=transport, timeout=timeout)
        self._sleep, self._max_retries, self._max_wait = sleep, max_retries, max_wait
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    def close(self) -> None:
        self._client.close()

    def analyze_expense(self, image: bytes) -> dict[str, Any]:
        """Read one receipt image. Retried on a throttle only: the call reads and never writes, so a repeat is safe, and the SDK guidance is backoff on those two errors."""
        if not image:
            raise ValueError("an empty image cannot be read")
        body = json.dumps({"Document": {"Bytes": base64.b64encode(image).decode("ascii")}}).encode("utf-8")
        base_headers = {"Content-Type": CONTENT_TYPE, "X-Amz-Target": "Textract.AnalyzeExpense"}
        attempt = 0
        while True:
            attempt += 1
            headers = dict(base_headers)
            headers.update(sign_v4(method="POST", host=self._host, path="/", headers=base_headers, body=body, region=self.region, access_key=self._ak,
                                   secret_key=self._sk, amz_date=self._now().strftime("%Y%m%dT%H%M%SZ"), session_token=self._token))
            try:
                return http.parsed(http.send(self._client, "POST", self._endpoint + "/", sleep=self._sleep, max_retries=self._max_retries, max_wait=self._max_wait,
                                             idempotent=True, content=body, headers=headers,
                                             rate_limited=lambda r: r.status_code == 400 and any(t in r.text[:300] for t in THROTTLES)))
            except ApiError as exc:
                if any(name in exc.body for name in DOCUMENT_ERRORS):
                    raise UnreadableDocument(exc.status, exc.messages, body=exc.body) from exc
                if any(name in exc.body for name in KEY_ERRORS):
                    raise AuthError(403, ["AWS refused the signature or the access key"]) from exc
                for name, words in ACCOUNT_ERRORS.items():
                    if name in exc.body:
                        raise AuthError(403, [words]) from exc
                raise

    @staticmethod
    def summary(document: dict[str, Any]) -> dict[str, tuple[Decimal, float]]:
        """{field type: (amount, confidence)} from the first expense document. A field that is not a number is left out, not guessed."""
        out: dict[str, tuple[Decimal, float]] = {}
        for doc in document.get("ExpenseDocuments", [])[:1]:
            for field in doc.get("SummaryFields", []):
                kind = field.get("Type", {}).get("Text")
                value = field.get("ValueDetection", {})
                try:
                    amount = Decimal(_plain_number(str(value.get("Text", ""))))
                except InvalidOperation:
                    continue
                # a discount is what was taken off, whichever way the receipt marks it
                if kind in ("DISCOUNT", "SAVINGS", "YOU_SAVED", "OTHER_DISCOUNT"):
                    amount = abs(amount)
                if kind and kind not in out:
                    out[kind] = (amount, float(value.get("Confidence", 0.0)))
        return out


def header(document: dict[str, Any]) -> dict[str, str]:
    """Who the first expense document is from, its date as printed, and the currency of its total. What the reader did not find is left out."""
    out: dict[str, str] = {}
    for doc in document.get("ExpenseDocuments", [])[:1]:
        for found in doc.get("SummaryFields", []):
            kind = found.get("Type", {}).get("Text")
            text = " ".join(str(found.get("ValueDetection", {}).get("Text") or "").split())
            if kind == "VENDOR_NAME" and text:
                out.setdefault("vendor", text[:120])
            elif kind == "INVOICE_RECEIPT_DATE" and text:
                out.setdefault("receipt_date", text[:40])
            code = (found.get("Currency") or {}).get("Code")
            if code and (kind == "TOTAL" or "currency" not in out):
                out["currency"] = str(code)[:3]
    return out


def reconcile(fields: dict[str, tuple[Decimal, float]], *, min_confidence: float = 90.0) -> list[str]:
    """Problems with a read receipt, empty when the figures hold together. SUBTOTAL less DISCOUNT plus TAX must equal TOTAL to the cent.

    A second deduction under another name ("SAVINGS", "YOU SAVED") with the same amount as the discount is the receipt repeating itself, and counting it twice is the pricing error this check
    exists for. Low confidence on any figure is a problem too: a person looks before it is saved.
    """
    problems: list[str] = []
    need = [k for k in ("SUBTOTAL", "TOTAL") if k not in fields]
    if need:
        return ["there is no %s" % " or ".join(k.lower() for k in need)]
    subtotal, total = fields["SUBTOTAL"][0], fields["TOTAL"][0]
    discount = fields.get("DISCOUNT", (Decimal(0), 100.0))[0]
    tax = fields.get("TAX", (Decimal(0), 100.0))[0]
    savings = [(k, v[0]) for k, v in fields.items() if k in ("SAVINGS", "YOU_SAVED", "OTHER_DISCOUNT")]
    for kind, amount in savings:
        if amount == discount and discount != 0:
            problems.append("%s repeats the discount of %s: count it once" % (kind.replace("_", " ").lower(), discount))
    if subtotal - discount + tax != total:
        problems.append("subtotal %s less discount %s plus tax %s is %s, not the total %s" % (subtotal, discount, tax, subtotal - discount + tax, total))
    for kind, (_, confidence) in fields.items():
        if kind in ("SUBTOTAL", "DISCOUNT", "TAX", "TOTAL") and confidence < min_confidence:
            problems.append("%s was read at %.0f percent confidence" % (kind.lower(), confidence))
    return problems
