"""A stand-in Klaviyo server, written from the pages saved in docs/vendor-contract/klaviyo (read 2026-12-10). It is not Klaviyo.

It speaks what those pages describe: `Authorization: Klaviyo-API-Key <key>` (a wrong or missing key is 401 with a JSON:API `errors` list), a required `revision` header in the format
YYYY-MM-DD[.suffix], the `application/vnd.api+json` media type (anything else is 415, the status table's "Unsupported Media Type"), and:

  * `POST /api/events`: `data.type` "event", `attributes.properties` (an object, at most 400 entries), `metric.data.attributes.name`, a profile with an id, email or phone number. The answer is 202 with no
    body. `time` must be after 1990 and at most a year ahead. "If the unique_id is repeated for the same profile and metric, only the first processed event will be recorded. If this is not present, this
    will use the time to the second", so two events without a unique_id inside one second collapse into one. `backfill: true` records the event and does NOT trigger flows. An event "allows you to create a
    new profile or update an existing profile's properties".
  * `POST /api/profile-import`: create or update by email, phone number or external id; 201 for a new profile, 200 for an existing one.
  * `POST /api/lists/{id}/relationships/profiles`: at most 1000 profiles; 204.
  * A request quota (`quota` per `window` seconds): the one past it is 429 with `Retry-After`, and the rate limit headers are absent on it, as the page says.

INVENTED by this stand-in, because the saved pages do not say: the exact error `code` and `title` strings, 404 for an unknown list or profile, which revision values are accepted (any date-shaped value),
and a flow as a plain mapping from a metric name to a flow name (a real flow is built in Klaviyo's interface; the saved pages describe no endpoint that creates one).
"""
from __future__ import annotations

import itertools
import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .fake_http import Answer, FakeHTTP, Seen

API_KEY = "stand-in-klaviyo-key"
REVISION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(\.[a-z]+)?$")
MAX_PROPERTIES = 400
MAX_LIST_ADD = 1000


class FakeKlaviyo(FakeHTTP):
    content_type = "application/vnd.api+json"

    def __init__(self, key: str = API_KEY, *, quota: int | None = None, window: float = 60.0, retry_after: int = 5, clock: Callable[[], float] = time.time):
        super().__init__()
        self.key, self.quota, self.window, self.retry_after, self.clock = key, quota, window, retry_after, clock
        self._stamps: list[float] = []
        self._ids = itertools.count(1)
        self.profiles: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.lists: dict[str, set[str]] = {}
        #: metric name -> flow name. A flow "runs" when a non-backfill event of that metric is recorded.
        self.flows: dict[str, str] = {}
        self.flow_runs: list[dict[str, str]] = []
        self._event_keys: set[tuple[str, str, str]] = set()
        #: The next n state changing requests are APPLIED and then their answer is dropped.
        self.lose_answers = 0

    # -- world
    def add_list(self, list_id: str = "L1") -> str:
        self.lists.setdefault(list_id, set())
        return list_id

    @staticmethod
    def _errors(status: int, title: str, detail: str, code: str = "invalid", headers: dict[str, str] | None = None) -> Answer:
        return status, headers or {}, {"errors": [{"id": "stand-in-error", "status": status, "code": code, "title": title, "detail": detail, "source": {"pointer": "/data"}, "meta": {}}]}

    def _handle(self, seen: Seen):
        result = super()._handle(seen)
        if self.lose_answers and seen.method in ("POST", "PUT", "PATCH") and result[0] < 300 and result[0] != 0:
            self.lose_answers -= 1
            return 0, {}, b"", True
        return result

    # -- routing
    def answer(self, seen: Seen) -> Answer:
        if seen.headers.get("authorization") != "Klaviyo-API-Key " + self.key:
            return self._errors(401, "Authentication credentials were not provided.", "Missing or invalid private API key.", "not_authenticated")
        revision = seen.headers.get("revision")
        if not revision or not REVISION_RE.match(revision):
            return self._errors(400, "Missing or invalid revision header.", "The revision header must be formatted YYYY-MM-DD[.suffix].", "invalid")
        if "application/vnd.api+json" not in seen.headers.get("content-type", ""):
            return self._errors(415, "Unsupported media type.", "The Content-Type header must be application/vnd.api+json.", "unsupported_media_type")
        if self.quota is not None:
            now = self.clock()
            self._stamps = [t for t in self._stamps if now - t < self.window]
            if len(self._stamps) >= self.quota:
                return self._errors(429, "Request was throttled.", "Expected available in %d seconds." % self.retry_after, "throttled", {"Retry-After": str(self.retry_after)})
            self._stamps.append(now)
        try:
            body = json.loads(seen.body.decode("utf-8")) if seen.body else {}
        except ValueError:
            return self._errors(400, "Invalid input.", "The body is not JSON.")
        if seen.method == "GET" and seen.path == "/api/accounts":
            return 200, {}, {"data": []}
        if seen.method == "POST" and seen.path == "/api/events":
            return self._event(body)
        if seen.method == "POST" and seen.path == "/api/profile-import":
            return self._profile_import(body)
        m = re.fullmatch(r"/api/lists/([^/]+)/relationships/profiles", seen.path)
        if seen.method == "POST" and m:
            return self._list_add(m.group(1), body)
        return self._errors(404, "Not found.", "No such path.", "not_found")

    # -- events
    def _identity(self, attrs: dict[str, Any], pid: str | None) -> str | None:
        if pid:
            return "id:%s" % pid
        for key in ("email", "phone_number", "external_id"):
            if attrs.get(key):
                return "%s:%s" % (key, str(attrs[key]).lower())
        return None

    def _event(self, body: dict[str, Any]) -> Answer:
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict) or data.get("type") != "event" or not isinstance(data.get("attributes"), dict):
            return self._errors(400, "Invalid input.", "data.type must be event with attributes.")
        a = data["attributes"]
        if not isinstance(a.get("properties"), dict):
            return self._errors(400, "Invalid input.", "properties is required and must be an object.")
        if len(a["properties"]) > MAX_PROPERTIES:
            return self._errors(400, "Invalid input.", "An event takes at most %d properties." % MAX_PROPERTIES)
        metric = (((a.get("metric") or {}).get("data") or {}).get("attributes") or {}).get("name")
        if not metric:
            return self._errors(400, "Invalid input.", "metric.data.attributes.name is required.")
        pdata = ((a.get("profile") or {}).get("data")) or {}
        pattrs = pdata.get("attributes") or {}
        ident = self._identity(pattrs, pdata.get("id"))
        if ident is None:
            return self._errors(400, "Invalid input.", "The profile needs an id, an email or a phone number.")
        now = self.clock()
        when = now
        if a.get("time"):
            try:
                when = datetime.fromisoformat(str(a["time"]).replace("Z", "+00:00")).timestamp()
            except ValueError:
                return self._errors(400, "Invalid input.", "time is not an ISO 8601 date-time.")
            if when < datetime(1990, 1, 1, tzinfo=timezone.utc).timestamp() or when > now + 366 * 86400:
                return self._errors(400, "Invalid input.", "time must be after 1990 and at most one year ahead.")
        unique = a.get("unique_id") or "t%d" % int(when)
        key = (ident, metric, str(unique))
        if ident not in self.profiles:
            self.profiles[ident] = {"id": pdata.get("id") or "01STANDIN%06d" % next(self._ids), "attributes": {}}
        profile = self.profiles[ident]
        profile["attributes"].update({k: v for k, v in pattrs.items() if v is not None})
        if key in self._event_keys:
            return 202, {}, b""  # "only the first processed event will be recorded"
        self._event_keys.add(key)
        self.events.append({"profile": ident, "metric": metric, "properties": a["properties"], "value": a.get("value"), "currency": a.get("value_currency"), "unique_id": a.get("unique_id"),
                            "backfill": bool(a.get("backfill")), "time": when})
        if metric in self.flows and not a.get("backfill"):
            self.flow_runs.append({"profile": ident, "flow": self.flows[metric], "metric": metric})
        return 202, {}, b""

    # -- profiles and lists
    def _profile_import(self, body: dict[str, Any]) -> Answer:
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict) or data.get("type") != "profile" or not isinstance(data.get("attributes"), dict):
            return self._errors(400, "Invalid input.", "data.type must be profile with attributes.")
        attrs = data["attributes"]
        ident = self._identity(attrs, data.get("id"))
        if ident is None:
            return self._errors(400, "Invalid input.", "A profile needs an email, a phone number or an external id.")
        created = ident not in self.profiles
        if created:
            self.profiles[ident] = {"id": "01STANDIN%06d" % next(self._ids), "attributes": {}}
        self.profiles[ident]["attributes"].update(attrs)
        profile = self.profiles[ident]
        return (201 if created else 200), {}, {"data": {"type": "profile", "id": profile["id"], "attributes": profile["attributes"]}}

    def _list_add(self, list_id: str, body: dict[str, Any]) -> Answer:
        if list_id not in self.lists:
            return self._errors(404, "Not found.", "The list does not exist.", "not_found")
        items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) and i.get("type") == "profile" and i.get("id") for i in items):
            return self._errors(400, "Invalid input.", "data must be a list of profile objects with ids.")
        if len(items) > MAX_LIST_ADD:
            return self._errors(400, "Invalid input.", "At most %d profiles per call." % MAX_LIST_ADD)
        known = {p["id"] for p in self.profiles.values()}
        missing = [i["id"] for i in items if i["id"] not in known]
        if missing:
            return self._errors(404, "Not found.", "Unknown profile %s." % missing[0], "not_found")
        self.lists[list_id].update(i["id"] for i in items)
        return 204, {}, b""
