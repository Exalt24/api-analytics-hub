"""A stand-in ServiceM8 server on 127.0.0.1, for tests, written from developer.servicem8.com (authentication, filtering, pagination, the job reference).

It speaks real HTTP and implements: `GET /api_1.0/<name>.json` with `$filter` (`FIELD OPERATOR 'VALUE'`, eq ne gt lt), `$top` (1 to 999; other values fall back to the default
of 1000, as the pages say) and `cursor` (start at -1; the next one in the `x-next-cursor` header, absent on the last page); `POST /api_1.0/<name>.json` answering the new uuid in
`x-record-uuid`; the `X-API-Key` header or a Bearer token; an access token that "lasts one hour" (here: `expire_access()` makes the next call a 401) and
`POST /oauth/access_token` with grant_type refresh_token.

Its own choices, none of them in the pages: the cursor is the index of the next row as a string; a 401 body is `{"message": ...}`; the refresh rotates the refresh token; `$filter` combined
with `cursor` is applied to the whole list before paging (the docs show no example of both).
"""
from __future__ import annotations

import re
import uuid
from typing import Any
from urllib.parse import parse_qs

from .fake_http import Answer, FakeHTTP, Seen

API_KEY = "sm8-test-key"
FILTER_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s+(eq|ne|gt|lt)\s+'([^']*)'\s*$")


class FakeServiceM8(FakeHTTP):
    def __init__(self, *, access_token: str = "access-1", refresh_token: str = "refresh-1"):
        super().__init__()
        self.access_token, self.refresh_token = access_token, refresh_token
        self.records: dict[str, list[dict[str, Any]]] = {"job": [], "company": []}
        self.refreshes = 0
        self._n = 0

    def add(self, name: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            return self._add(name, **fields)

    def _add(self, name: str, **fields: Any) -> dict[str, Any]:
        """The insert itself. `answer()` runs with the lock already held, so it calls this one."""
        self._n += 1
        row = {"uuid": "u%04d" % self._n, "active": 1, **fields}
        self.records.setdefault(name, []).append(row)
        return row

    def expire_access(self) -> None:
        with self._lock:
            self.access_token = "expired-" + self.access_token

    def _ok(self, seen: Seen) -> bool:
        key = seen.headers.get("x-api-key")
        bearer = seen.headers.get("authorization", "")
        return key == API_KEY or (bearer.startswith("Bearer ") and bearer[7:] == self.access_token and not bearer[7:].startswith("expired-"))

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/oauth/access_token" and seen.method == "POST":
            form = {k: v[0] for k, v in parse_qs(seen.body.decode()).items()}
            if form.get("grant_type") != "refresh_token" or form.get("refresh_token") != self.refresh_token or not form.get("client_id") or not form.get("client_secret"):
                return 400, {}, {"error": "invalid_grant"}
            self.refreshes += 1
            self.access_token = "access-%d" % (self.refreshes + 1)
            self.refresh_token = "refresh-%d" % (self.refreshes + 1)
            return 200, {}, {"access_token": self.access_token, "token_type": "bearer", "expires_in": 3600, "refresh_token": self.refresh_token}
        m = re.match(r"^/api_1\.0/([a-z_]+)\.json$", seen.path)
        if not m:
            return 404, {}, {"message": "Not found"}
        if not self._ok(seen):
            return 401, {}, {"message": "Unauthorized"}
        name = m.group(1)
        if seen.method == "POST":
            import json as _json
            record = _json.loads(seen.body or b"{}")
            row = self._add(name, **record)
            return 200, {"x-record-uuid": row["uuid"]}, {"message": "OK"}
        rows = list(self.records.get(name, []))
        if "$filter" in seen.query:
            f = FILTER_RE.match(seen.query["$filter"])
            if not f:
                return 400, {}, {"message": "Bad filter"}
            field, op, value = f.groups()
            ops = {"eq": lambda a: str(a) == value, "ne": lambda a: str(a) != value, "gt": lambda a: str(a) > value, "lt": lambda a: str(a) < value}
            rows = [r for r in rows if ops[op](r.get(field, ""))]
        top = seen.query.get("$top")
        size = int(top) if top and top.isdigit() and 1 <= int(top) <= 999 else 1000
        cursor = seen.query.get("cursor")
        if cursor is None:
            return 200, {}, rows[:size]            # $top alone: the first batch and no next cursor
        start = 0 if cursor == "-1" else int(cursor)
        page = rows[start:start + size]
        headers = {"x-next-cursor": str(start + size)} if start + size < len(rows) else {}
        return 200, headers, page
