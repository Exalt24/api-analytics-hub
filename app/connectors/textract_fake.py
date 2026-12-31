"""A stand-in Amazon Textract endpoint on 127.0.0.1, for tests, written from the AWS documentation (AnalyzeExpense, the JSON 1.1 protocol, Signature Version 4).

It checks what AWS checks first: the `X-Amz-Target`, the content type, and the Signature Version 4 signature, recomputed here from the request it received with the account's secret key
(a wrong secret or a body changed after signing is a 400 `SignatureDoesNotMatch`; an unknown access key is a 403 `UnrecognizedClientException`). It then answers `ExpenseDocuments[]` from
the receipt the test loaded for the image's SHA-256, and can be told to throttle the next N calls (a 400 `ThrottlingException`).

Its own choices, UNVERIFIED: the error body is `{"__type": ..., "message": ...}`; confidence figures are whatever the test sets; it does not read pixels, the receipt is looked up by image hash.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..orchestration.textract import sign_v4
from .fake_http import Answer, FakeHTTP, Seen

ACCESS_KEY, SECRET_KEY, REGION = "AKIA" + "TEST" * 4, "test-secret-key-0123456789", "us-east-1"


def field(kind: str, text: str, confidence: float = 99.0, currency: str | None = None) -> dict[str, Any]:
    found: dict[str, Any] = {"Type": {"Text": kind, "Confidence": 99.0}, "ValueDetection": {"Text": text, "Confidence": confidence}}
    if currency:
        found["Currency"] = {"Code": currency, "Confidence": confidence}
    return found


class FakeTextract(FakeHTTP):
    content_type = "application/x-amz-json-1.1"

    def __init__(self) -> None:
        super().__init__()
        self.receipts: dict[str, list[dict[str, Any]]] = {}
        self.throttle = 0
        #: images the reader fails on with a server error, by their SHA-256
        self.broken: set[str] = set()

    def load(self, image: bytes, summary_fields: list[dict[str, Any]]) -> None:
        self.receipts[hashlib.sha256(image).hexdigest()] = summary_fields

    def answer(self, seen: Seen) -> Answer:
        h = seen.headers
        if seen.method != "POST" or h.get("x-amz-target") != "Textract.AnalyzeExpense" or h.get("content-type") != "application/x-amz-json-1.1":
            return 400, {}, {"__type": "UnknownOperationException", "message": "bad target or content type"}
        auth = h.get("authorization", "")
        if "Credential=" + ACCESS_KEY + "/" not in auth:
            return 403, {}, {"__type": "UnrecognizedClientException", "message": "The security token included in the request is invalid."}
        signed_names = auth.split("SignedHeaders=")[1].split(",")[0].split(";")
        base = {n: h[n] for n in signed_names if n not in ("host", "x-amz-date", "x-amz-security-token")}
        expect = sign_v4(method="POST", host=h["host"], path=seen.path, headers=base, body=seen.body, region=REGION, access_key=ACCESS_KEY, secret_key=SECRET_KEY,
                         amz_date=h.get("x-amz-date", ""), session_token=h.get("x-amz-security-token"))
        if expect["Authorization"] != auth:
            return 400, {}, {"__type": "SignatureDoesNotMatch", "message": "The request signature we calculated does not match the signature you provided."}
        if self.throttle > 0:
            self.throttle -= 1
            return 400, {}, {"__type": "ThrottlingException", "message": "Rate exceeded"}
        import base64
        image = base64.b64decode(json.loads(seen.body)["Document"]["Bytes"])
        if hashlib.sha256(image).hexdigest() in self.broken:
            return 500, {}, {"__type": "InternalServerError", "message": "try again"}
        fields = self.receipts.get(hashlib.sha256(image).hexdigest())
        if fields is None:
            return 400, {}, {"__type": "UnsupportedDocumentException", "message": "unsupported document"}
        return 200, {}, {"DocumentMetadata": {"Pages": 1}, "ExpenseDocuments": [{"ExpenseIndex": 1, "SummaryFields": fields, "LineItemGroups": []}]}
