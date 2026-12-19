"""A stand-in ServiceTitan server on 127.0.0.1, for tests, written from help.servicetitan.com (API dev portal v2 getting started) and the integration references beside it.

It implements: `POST /connect/token` (form, client_credentials, the id and secret made for one tenant); every API call needing `Authorization: Bearer <token>` AND `ST-App-Key`;
`GET /<module>/v2/tenant/<tenant>/<resource>` answering `{"page", "pageSize", "hasMore", "data"}` for `page` and `pageSize`; a token that goes stale (`expire_tokens()` makes every
issued token a 401).

Its own choices, UNVERIFIED against the pages read: the paging envelope above, a token valid until expired by the test, a 401 body of `{"title": ..., "status": 401}`, and that a tenant
in the path other than the one the credentials were made for is a 403.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen

TENANT, CLIENT_ID, CLIENT_SECRET, APP_KEY = "1234567", "cid.test", "secret-test", "ak1.test"


class FakeServiceTitan(FakeHTTP):
    def __init__(self) -> None:
        super().__init__()
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.issued: list[str] = []
        self.revoked: set[str] = set()

    def set_rows(self, module: str, resource: str, rows: list[dict[str, Any]]) -> None:
        self.rows["%s/%s" % (module, resource)] = rows

    def expire_tokens(self) -> None:
        with self._lock:
            self.revoked.update(self.issued)

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/connect/token" and seen.method == "POST":
            form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
            if form.get("grant_type") != "client_credentials" or form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
                return 400, {}, {"error": "invalid_client"}
            token = "tok-%d" % (len(self.issued) + 1)
            self.issued.append(token)
            return 200, {}, {"access_token": token, "token_type": "Bearer", "expires_in": 900}
        m = re.match(r"^/([a-z]+)/v2/tenant/(\d+)/([a-z\-]+)$", seen.path)
        if not m:
            return 404, {}, {"title": "Not Found", "status": 404}
        bearer = seen.headers.get("authorization", "")
        token = bearer[7:] if bearer.startswith("Bearer ") else ""
        if token not in self.issued or token in self.revoked or seen.headers.get("st-app-key") != APP_KEY:
            return 401, {}, {"title": "Unauthorized", "status": 401}
        module, tenant, resource = m.groups()
        if tenant != TENANT:
            return 403, {}, {"title": "Forbidden", "status": 403}
        rows = self.rows.get("%s/%s" % (module, resource), [])
        page, size = int(seen.query.get("page", "1")), int(seen.query.get("pageSize", "50"))
        if page < 1 or size < 1:
            return 400, {}, {"title": "Bad Request", "status": 400}
        chunk = rows[(page - 1) * size: page * size]
        return 200, {}, {"page": page, "pageSize": size, "hasMore": page * size < len(rows), "data": chunk}
