"""Signing and digest checks for Sumsub style requests and webhooks.

Written from Sumsub's public pages (docs/vendor-contract/sumsub/):
- a request carries X-App-Token, X-App-Access-Ts (seconds since the Unix epoch) and
  X-App-Access-Sig, the lowercase hex HMAC-SHA256, with the secret key, of
  timestamp + upper case method + request URI with its query + the body exactly as sent;
- a webhook carries X-Payload-Digest and X-Payload-Digest-Alg (HMAC_SHA256_HEX,
  HMAC_SHA512_HEX or the deprecated HMAC_SHA1_HEX), computed over the raw body bytes.
"""
from __future__ import annotations

import hashlib
import hmac

DIGESTS = {
    "HMAC_SHA256_HEX": hashlib.sha256,
    "HMAC_SHA512_HEX": hashlib.sha512,
    "HMAC_SHA1_HEX": hashlib.sha1,
}


def request_signature(secret: str, ts: int, method: str, path: str, body: bytes = b"") -> str:
    """The X-App-Access-Sig value. `path` starts with a slash and keeps its query string."""
    message = str(ts).encode() + method.upper().encode() + path.encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def payload_digest(secret: str, raw: bytes, alg: str = "HMAC_SHA256_HEX") -> str:
    """The X-Payload-Digest value for a webhook body."""
    return hmac.new(secret.encode(), raw, DIGESTS[alg]).hexdigest()


def digest_matches(secret: str, raw: bytes, digest: str | None, alg: str | None,
                   allow_sha1: bool = False) -> bool:
    """True only for a known algorithm and an equal digest, compared in constant time."""
    if not digest or not alg or alg not in DIGESTS:
        return False
    if alg == "HMAC_SHA1_HEX" and not allow_sha1:
        return False
    expected = payload_digest(secret, raw, alg)
    return hmac.compare_digest(expected, digest.strip().lower())
