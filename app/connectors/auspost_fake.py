"""Stand-in for the Australia Post PAC and Track Items APIs on 127.0.0.1, written from the pages in docs/vendor-contract/auspost/.

From the pages: the paths, the `auth-key`, Basic auth and `account-number` headers, the answer shapes, the 10 id limit (error 51101), the per id ESB-10001 error, 10 tracking calls a minute
and the 429 body. This stand-in's own choice, because the pages do not give it: a wrong key answers 401, a missing parameter answers 400, and the prices are made up.
"""
from __future__ import annotations

import base64
import time
from typing import Callable

from .fake_http import Answer, FakeHTTP, Seen

PARCEL_PARAMS = ("from_postcode", "to_postcode", "length", "width", "height", "weight")
SERVICES = {"AUS_PARCEL_REGULAR": ("Parcel Post", "12.40"), "AUS_PARCEL_EXPRESS": ("Express Post", "17.40")}


def _errors(status: int, code: str, name: str) -> Answer:
    return status, {}, {"errors": [{"code": code, "name": name, "message": name}]}


class FakeAusPost(FakeHTTP):
    def __init__(self, *, pac_key: str = "test-pac-key", api_key: str = "test-key", password: str = "test-password", account_number: str = "0000000000",
                 tracks_per_minute: int = 10, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.pac_key, self.api_key, self.password, self.account_number = pac_key, api_key, password, account_number
        self.tracks_per_minute, self.clock = tracks_per_minute, clock
        self.track_times: list[float] = []
        self.parcels: dict[str, list[tuple[str, str, str]]] = {}

    def add_parcel(self, tracking_id: str, events: list[tuple[str, str, str]]) -> None:
        """`events` newest first, each (description, location, ISO date). The newest description is the parcel's status."""
        self.parcels[tracking_id] = list(events)

    def answer(self, seen: Seen) -> Answer:
        if seen.path == "/shipping/v1/track":
            return self._track(seen)
        if seen.path in ("/postage/parcel/domestic/service.json", "/postage/parcel/domestic/calculate.json"):
            return self._postage(seen)
        return _errors(404, "STANDIN-404", "no such resource")

    def _postage(self, seen: Seen) -> Answer:
        if seen.headers.get("auth-key") != self.pac_key:
            return _errors(401, "STANDIN-401", "wrong key")
        wanted = PARCEL_PARAMS + (("service_code",) if seen.path.endswith("calculate.json") else ())
        missing = [p for p in wanted if not seen.query.get(p)]
        if missing:
            return _errors(400, "STANDIN-400", "missing " + ", ".join(missing))
        if seen.path.endswith("service.json"):
            return 200, {}, {"services": {"service": [{"code": c, "name": n, "price": p} for c, (n, p) in SERVICES.items()]}}
        if seen.query["service_code"] not in SERVICES:
            return _errors(400, "STANDIN-400", "unknown service_code")
        name, price = SERVICES[seen.query["service_code"]]
        return 200, {}, {"postage_result": {"service": name, "delivery_time": "Delivered in 4 business days", "total_cost": price,
                                            "costs": {"cost": {"item": name, "cost": price}}}}

    def _track(self, seen: Seen) -> Answer:
        expected = "Basic " + base64.b64encode(("%s:%s" % (self.api_key, self.password)).encode()).decode()
        if seen.headers.get("authorization") != expected or seen.headers.get("account-number") != self.account_number:
            return _errors(401, "STANDIN-401", "wrong credentials")
        now = self.clock()
        self.track_times = [t for t in self.track_times if now - t < 60]
        if len(self.track_times) >= self.tracks_per_minute:
            return 429, {}, {"errors": [{"message": "Too many requests", "error_code": "API_002", "error_name": "Too many requests"}]}
        self.track_times.append(now)
        ids = [i for i in seen.query.get("tracking_ids", "").split(",") if i]
        if not ids:
            return _errors(400, "51100", "TRACKING_IDS_MISSING")
        if len(ids) > 10:
            return _errors(400, "51101", "TOO_MANY_AP_TRACKING_IDS")
        results = []
        for tracking_id in ids:
            events = self.parcels.get(tracking_id)
            if events is None:
                results.append({"tracking_id": tracking_id, "errors": [{"code": "ESB-10001", "name": "Invalid tracking ID"}]})
                continue
            results.append({"tracking_id": tracking_id, "status": events[0][0], "trackable_items": [{
                "article_id": tracking_id, "product_type": "eParcel", "status": events[0][0],
                "events": [{"description": d, "location": loc, "date": when} for d, loc, when in events]}]})
        return 200, {}, {"tracking_results": results}
