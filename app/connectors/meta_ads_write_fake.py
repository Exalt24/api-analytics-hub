"""A stand-in for the Marketing API's campaign writes, written from the pages saved in docs/vendor-contract/meta-marketing (read 2026-12-10). It is not Meta.

It speaks what those pages describe, under `/v26.0` (the version the repo's read connectors call; the saved examples show v25.0 and v27.0): `POST /act_{id}/campaigns` with `name`, `objective`,
`status` (only ACTIVE and PAUSED at creation), `special_ad_categories` (required) and `spend_cap`; `POST /{id}` updates of `status`, `spend_cap` and `daily_budget`, answered `{"success": true}`;
and `GET /act_{id}/campaigns` with `fields`, `limit` and an `after` cursor. A campaign set to PAUSED gives its ad sets the effective status CAMPAIGN_PAUSED. An error is
`{"error": {"message", "type", "code", "error_subcode", "fbtrace_id"}}`: 190 for a bad token, 100 for an invalid parameter or a missing object, and a throttle (`throttle(n, minutes)`) answers the codes
17 or 4 with an `X-Business-Use-Case-Usage` header whose `estimated_time_to_regain_access` is in minutes.

Also served, for ad ranking: `GET /act_{id}/insights` at `level=ad`, `time_increment=1`, a `time_range` of `since` and `until` and an `after` cursor (rows set with `add_insight`: money as numeric
strings in major units, `actions` and `action_values` lists whose `omni_purchase` entry carries the `7d_click` value), and `GET /{id}?fields=` for an ad, ad set or campaign (`daily_budget` and
`spend_cap` as strings of minor units, `effective_status`).

INVENTED by this stand-in, because the saved pages do not say: the HTTP status of an error (400), the cursor format, the message texts, the id numbers, ad and ad set names, the message of a refused write (`deny_writes`, code 200), the smallest spend cap it accepts (it takes any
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
        #: Insight rows served by `GET /act_{id}/insights`, shaped as the Marketing API shapes them (numeric strings, `actions` and `action_values` lists).
        self.insights: list[dict[str, Any]] = []
        #: The next n creates and updates are APPLIED and then their answer is dropped.
        self.lose_answers = 0
        #: True refuses every create and update the way a token without ads_management is refused (code 200); reads still work.
        self.deny_writes = False
        self.currency = "USD"

    # -- world
    def throttle(self, times: int = 1, minutes: float = 1.0, code: int = 17) -> None:
        self._throttle.extend([(code, minutes)] * times)

    def add_adset(self, campaign_id: str, daily_budget: int = 1000, name: str | None = None) -> str:
        sid = str(next(self._ids))
        self.adsets[sid] = {"id": sid, "campaign_id": campaign_id, "daily_budget": daily_budget, "status": "ACTIVE", "name": name or "Ad set " + sid}
        return sid

    def add_ad(self, adset_id: str, status: str = "ACTIVE", name: str | None = None) -> str:
        aid = str(next(self._ids))
        self.ads[aid] = {"id": aid, "adset_id": adset_id, "campaign_id": self.adsets[adset_id]["campaign_id"], "status": status, "name": name}
        return aid

    def add_insight(self, ad_id: str, day: str, spend: str, impressions: str = "1000", purchases: str | None = None, value: str | None = None, currency: str = "USD") -> None:
        """One day of one ad. `purchases` and `value` None leave `actions` and `action_values` out of the row, as an ad with no reported purchase does."""
        ad = self.ads[ad_id]
        row: dict[str, Any] = {"ad_id": ad_id, "ad_name": ad.get("name") or "Ad " + ad_id, "adset_id": ad["adset_id"], "adset_name": self.adsets[ad["adset_id"]]["name"], "campaign_id": ad["campaign_id"], "account_currency": currency, "spend": spend,
                               "impressions": impressions, "date_start": day, "date_stop": day}
        if purchases is not None:
            row["actions"] = [{"action_type": "omni_purchase", "7d_click": purchases}]
        if value is not None:
            row["action_values"] = [{"action_type": "omni_purchase", "7d_click": value}]
        self.insights.append(row)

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
        if self.deny_writes and seen.method == "POST":
            return self._error(200, "(#200) The ad account owner has not granted ads_management permission")
        if seen.method == "GET" and re.fullmatch(r"/act_\w+", path):
            return 200, {}, {"id": path[1:], "currency": self.currency}
        m = re.fullmatch(r"/act_(\w+)/campaigns", path)
        if m and seen.method == "POST":
            return self._create_campaign(m.group(1), form)
        if m and seen.method == "GET":
            return self._list_campaigns(m.group(1), seen)
        m = re.fullmatch(r"/act_(\w+)/insights", path)
        if m and seen.method == "GET":
            return self._list_insights(seen)
        m = re.fullmatch(r"/(\w+)", path)
        if m and seen.method == "GET":
            return self._read(m.group(1), seen)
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

    def _read(self, oid: str, seen: Seen) -> Answer:
        obj = self.campaigns.get(oid) or self.adsets.get(oid) or self.ads.get(oid)
        if obj is None:
            return self._error(100, "Unsupported get request. Object with ID '%s' does not exist." % oid)
        out: dict[str, Any] = {"id": oid}
        for f in [f for f in (seen.query.get("fields") or "id").split(",") if f]:
            if f == "effective_status":
                out[f] = self.effective_status(oid)
            elif f in ("daily_budget", "spend_cap") and obj.get(f) is not None:
                out[f] = str(obj[f])  # the pages show budgets as strings of minor units
            elif f in obj and f != "id":
                out[f] = obj[f]
        return 200, {}, out

    def _list_insights(self, seen: Seen) -> Answer:
        if seen.query.get("level") != "ad" or seen.query.get("time_increment") != "1":
            return self._error(100, "this stand-in serves level=ad with time_increment=1 only")
        try:
            window = json.loads(seen.query.get("time_range", ""))
            since, until = window["since"], window["until"]
        except (ValueError, KeyError, TypeError):
            return self._error(100, "Invalid parameter: time_range")
        rows = [r for r in self.insights if since <= r["date_start"] <= until]
        limit = max(1, min(int(seen.query.get("limit", "25")), 500))
        start = int(seen.query.get("after", "0") or 0)
        page = rows[start:start + limit]
        end = start + len(page)
        out: dict[str, Any] = {"data": page, "paging": {"cursors": {"before": str(start), "after": str(end)}}}
        if end < len(rows):
            out["paging"]["next"] = "https://graph.facebook.com/%s%s?after=%d" % (VERSION, seen.path[len(VERSION) + 1:], end)
        return 200, {}, out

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
