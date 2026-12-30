"""ServiceTitan connector: jobs opened and completed per day.

Reads `jpm/v2/tenant/<id>/jobs` through app/orchestration/servicetitan.py with the tenant's client credentials and the app's key. A job is opened on `createdOn` and
finished on `completedOn`, cut into days in `time_zone` (default UTC). NOT CONFIRMED on a page read: those two field names and the paging envelope; a job without
`createdOn` is refused, so another shape is an error rather than a day of zeros. Built and tested against the stand-in server in servicetitan_fake.py.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.orchestration.errors import ApiError
from app.orchestration.servicetitan import PRODUCTION_API, PRODUCTION_AUTH, ServiceTitanClient

from .field_service import JobCounter, call, operator_address

SUPPORTED = frozenset({"st_jobs_created", "st_jobs_completed"})


class ServiceTitanConnector(JobCounter):
    platform = "servicetitan"
    supported_metrics = SUPPORTED
    what = "ServiceTitan"
    created_key, completed_key = "st_jobs_created", "st_jobs_completed"

    def __init__(self, *, tenant_id: str, client_id: str, client_secret: str, app_key: str, time_zone: str = "UTC", **client_options: Any):
        if not str(tenant_id).isdigit():
            raise ValueError("a ServiceTitan tenant id is digits")
        try:
            self._zone = ZoneInfo(time_zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("time_zone must be an IANA zone such as America/New_York, got %r" % (time_zone,)) from None
        client_options.setdefault("api_base", operator_address("SERVICETITAN_API_URL", PRODUCTION_API))
        client_options.setdefault("auth_base", operator_address("SERVICETITAN_AUTH_URL", PRODUCTION_AUTH))
        self._client = ServiceTitanClient(tenant_id=tenant_id, client_id=client_id, client_secret=client_secret, app_key=app_key, **client_options)
        self._tenant = str(tenant_id)

    @property
    def external_account(self) -> str:
        return "tenant %s" % self._tenant

    async def verify(self) -> str:
        await call(self.what, lambda: next(iter(self._client.list_all("jpm", "jobs", page_size=1)), None))
        return "ServiceTitan tenant %s" % self._tenant

    def _jobs(self):
        return self._client.list_all("jpm", "jobs")

    def _local_day(self, value: Any) -> date:
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise ApiError(200, ["a job's date is not an ISO 8601 timestamp"]) from None
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(self._zone).date()

    def _days(self, job: dict[str, Any]) -> tuple[date | None, date | None]:
        if not job.get("createdOn"):
            raise ApiError(200, ["a job has no createdOn"])
        return self._local_day(job["createdOn"]), self._local_day(job["completedOn"]) if job.get("completedOn") else None
