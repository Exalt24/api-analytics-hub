"""Stand-in Jobber, ERPNext and NetSuite servers on 127.0.0.1, for the tests of app/orchestration/jobber.py, erpnext.py and netsuite.py.

They answer what the vendors' public pages describe. Their own choices, unverified against the vendors: the shape of error bodies, the THROTTLED code, the cursor text, and the status a
refused credential gets. They are stand-ins, not recordings of a vendor.
"""
from __future__ import annotations

import json
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "jobber-access-token"
API_KEY, API_SECRET = "erp-key", "erp-secret"
NS_TOKEN = "netsuite-access-token"


class FakeJobber(FakeHTTP):
    def __init__(self, *, page_size: int = 50) -> None:
        super().__init__()
        self.page_size = page_size
        self.rows: dict[str, list[dict[str, Any]]] = {"jobs": [], "invoices": []}
        #: The next N queries answer THROTTLED.
        self.throttle = 0

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Bearer " + TOKEN:
            return 401, {}, {"message": "Unauthorized"}
        if not seen.headers.get("x-jobber-graphql-version"):
            return 400, {}, {"message": "version header missing"}
        if self.throttle:
            self.throttle -= 1
            return 200, {}, {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}
        body = json.loads(seen.body)
        key = "jobs" if "jobs(" in body["query"] else "invoices"
        start = int(body["variables"].get("after") or 0)
        page = self.rows[key][start:start + self.page_size]
        end = start + len(page)
        return 200, {}, {"data": {key: {"nodes": page, "pageInfo": {"hasNextPage": end < len(self.rows[key]), "endCursor": str(end)}}}}


class FakeERPNext(FakeHTTP):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, list[dict[str, Any]]] = {"Sales Invoice": [], "Sales Order": []}

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "token %s:%s" % (API_KEY, API_SECRET):
            return 401, {}, {"message": "invalid token"}
        doctype = seen.path.removeprefix("/api/resource/").replace("%20", " ")
        if seen.method != "GET" or doctype not in self.docs:
            return 404, {}, {"message": "not found"}
        rows = sorted(self.docs[doctype], key=lambda r: r["name"])
        for field, op, value in json.loads(seen.query.get("filters", "[]")):
            if op != "=":
                return 400, {}, {"message": "operator not supported by the stand-in"}
            rows = [r for r in rows if r.get(field) == value]
        start, length = int(seen.query["limit_start"]), int(seen.query["limit_page_length"])
        fields = json.loads(seen.query["fields"])
        return 200, {}, {"data": [{f: r.get(f) for f in fields} for r in rows[start:start + length]]}


class FakeNetSuite(FakeHTTP):
    def __init__(self, *, page_cap: int = 1000) -> None:
        super().__init__()
        self.page_cap = page_cap
        self.tables: dict[str, list[dict[str, Any]]] = {"CustInvc": [], "SalesOrd": []}

    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Bearer " + NS_TOKEN:
            return 401, {}, {"message": "Invalid login attempt."}
        if seen.headers.get("prefer") != "transient":
            return 400, {}, {"message": "Prefer: transient is required"}
        if seen.method != "POST" or seen.path != "/services/rest/query/v1/suiteql":
            return 404, {}, {"message": "not found"}
        q = json.loads(seen.body)["q"]
        rows = self.tables["CustInvc" if "'CustInvc'" in q else "SalesOrd"]
        offset, limit = int(seen.query["offset"]), min(int(seen.query["limit"]), self.page_cap)
        page = rows[offset:offset + limit]
        return 200, {}, {"items": page, "count": len(page), "offset": offset, "totalResults": len(rows), "hasMore": offset + len(page) < len(rows)}
