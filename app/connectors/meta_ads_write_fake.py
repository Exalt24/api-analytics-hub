"""A stand-in for the Marketing API's campaign writes, written from the pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10). It is not Meta.

It speaks what those pages describe, under `/v26.0` (the version the repo's read connectors call; the saved examples show v25.0 and v27.0): `POST /act_{id}/campaigns` with `name`, `objective`,
`status` (only ACTIVE and PAUSED at creation), `special_ad_categories` (required) and `spend_cap`; `POST /{id}` updates of `status`, `spend_cap` and `daily_budget`, answered `{"success": true}`;
and `GET /act_{id}/campaigns` with `fields`, `limit` and an `after` cursor. A campaign set to PAUSED gives its ad sets the effective status CAMPAIGN_PAUSED. An error is
`{"error": {"message", "type", "code", "error_subcode", "fbtrace_id"}}`: 190 for a bad token, 100 for an invalid parameter or a missing object, and a throttle (`throttle(n, minutes)`) answers the codes
17 or 4 with an `X-Business-Use-Case-Usage` header whose `estimated_time_to_regain_access` is in minutes.

INVENTED by this stand-in, because the saved pages do not say: the HTTP status of an error (400), the cursor format, the message texts, the id numbers, the smallest spend cap it accepts (it takes any
positive integer), and that a replayed create makes a second campaign (the pages name no idempotency key).
"""
from __future__ import annotations

import itertools
import json
import re
from urllib.parse import parse_qs
from typing import Any

from .fake_http import Answer, FakeHTTP, Seen

TOKEN = "stand-in-meta-token"
VERSION = "v26.0"
NO_SPEND_CAP = 922337203685478


class FakeMetaWrites(FakeHTTP):
    def __init__(self, token: str = TOKEN):
        super().__init__()
        self.token = token
        self._ids = itertools.count(120000000000001)
        self.campaigns: dict[str, dict[str, Any]] = {}
        self.adsets: dict[str, dict[str, Any]] = {}
        self.ads: dict[str, dict[str, Any]] = {}
        self._throttle: list[tuple[int, float]] = []
        #: The next n creates and updates are APPLIED and then their answer is dropped.
        self.lose_answers = 0

    # -- world
    def throttle(self, times: int = 1, minutes: float = 1.0, code: int = 17) -> None:
        self._throttle.extend([(code, minutes)] * times)

    def add_adset(self, campaign_id: str, daily_budget: int = 1000) -> str:
        sid = str(next(self._ids))
        self.adsets[sid] = {"id": sid, "campaign_id": campaign_id, "daily_budget": daily_budget, "status": "ACTIVE"}
        return sid

    def effective_status(self, object_id: str) -> str:
        obj = self.adsets.get(object_id) or self.campaigns.get(object_id) or self.ads.get(object_id)
        parent = self.campaigns.get(obj.get("campaign_id", "")) if obj else None
        if obj and obj.get("status") == "ACTIVE" and parent and parent["status"] == "PAUSED":
            return "CAMPAIGN_PAUSED"
        return obj["status"] if obj else "MISSING"

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method == "POST" and result[0] == 200:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    @staticmethod
    def _error(code: int, message: str, sub: int | None = None, headers: dict[str, str] | None = None) -> Answer:
        err: dict[str, Any] = {"message": message, "type": "OAuthException" if code in (190, 200) else "GraphMethodException", "code": code, "fbtrace_id": "STANDIN"}
        if sub is not None:
            err["error_subcode"] = sub
        return 400, headers or {}, {"error": err}

    # -- routing
    def answer(self, seen: Seen) -> Answer:
        form = {k: v[0] for k, v in parse_qs(seen.body.decode("utf-8"), keep_blank_values=True).items()} if seen.body else {}
        token = seen.query.get("access_token") or form.get("access_token")
        if token != self.token:
            return self._error(190, "Invalid OAuth access token.", 460)
        if self._throttle:
            code, minutes = self._throttle.pop(0)
            usage = {"1234567": [{"type": "ads_management", "call_count": 100, "total_cputime": 25, "total_time": 25, "estimated_time_to_regain_access": minutes}]}
            return self._error(code, "(#%d) Calls to this api have exceeded the rate limit." % code, None, {"X-Business-Use-Case-Usage": json.dumps(usage)})
        prefix = "/" + VERSION
        if not seen.path.startswith(prefix + "/"):
            return self._error(100, "Unknown path components: %s" % seen.path)
        path = seen.path[len(prefix):]
        m = re.fullmatch(r"/act_(\w+)/campaigns", path)
        if m and seen.method == "POST":
            return self._create_campaign(m.group(1), form)
        if m and seen.method == "GET":
            return self._list_campaigns(m.group(1), seen)
        m = re.fullmatch(r"/(\w+)", path)
        if m and seen.method == "POST":
            return self._update(m.group(1), form)
        return self._error(100, "Unsupported request")

    def _create_campaign(self, account: str, form: dict[str, str]) -> Answer:
        for field in ("name", "objective", "special_ad_categories"):
            if not form.get(field):
                return self._error(100, "Invalid parameter", 1815057) if field != "special_ad_categories" else self._error(100, "special_ad_categories is required")
        status = form.get("status", "PAUSED")
        if status not in ("ACTIVE", "PAUSED"):
            return self._error(100, "Only ACTIVE and PAUSED are valid during creation.")
        try:
            json.loads(form["special_ad_categories"])
            cap = int(form["spend_cap"]) if form.get("spend_cap") else None
        except ValueError:
            return self._error(100, "Invalid parameter")
        cid = str(next(self._ids))
        self.campaigns[cid] = {"id": cid, "name": form["name"], "objective": form["objective"], "status": status, "spend_cap": cap, "account": account}
        return 200, {}, {"id": cid}

    def _update(self, oid: str, form: dict[str, str]) -> Answer:
        obj = self.campaigns.get(oid) or self.adsets.get(oid) or self.ads.get(oid)
        if obj is None:
            return self._error(100, "Unsupported post request. Object with ID '%s' does not exist." % oid)
        for field, value in form.items():
            if field == "access_token":
                continue
            if field == "status":
                if value not in ("ACTIVE", "PAUSED", "DELETED", "ARCHIVED"):
                    return self._error(100, "Invalid parameter")
                obj["status"] = value
            elif field in ("spend_cap", "daily_budget"):
                try:
                    obj[field] = int(value)
                except ValueError:
                    return self._error(100, "Invalid parameter")
            else:
                return self._error(100, "Invalid parameter: %s" % field)
        return 200, {}, {"success": True}

    def _list_campaigns(self, account: str, seen: Seen) -> Answer:
        rows = [c for c in self.campaigns.values() if c["account"] == account]
        limit = max(1, min(int(seen.query.get("limit", "25")), 500))
        start = int(seen.query.get("after", "0") or 0)
        page = rows[start:start + limit]
        out: dict[str, Any] = {"data": [{"id": c["id"], "name": c["name"], "status": c["status"], "effective_status": self.effective_status(c["id"]), "spend_cap": str(c["spend_cap"]) if c["spend_cap"] else None}
                                        for c in page]}
        if start + limit < len(rows):
            nxt = str(start + limit)
            out["paging"] = {"cursors": {"before": str(start), "after": nxt}, "next": "https://graph.facebook.com/%s/act_%s/campaigns?after=%s" % (VERSION, account, nxt)}
        else:
            out["paging"] = {"cursors": {"before": str(start), "after": str(start + len(page))}}
        return 200, {}, out
