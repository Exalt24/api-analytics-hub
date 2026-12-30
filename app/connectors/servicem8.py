"""ServiceM8 connector: jobs opened and completed per day, for a trade business.

Reads job.json through app/orchestration/servicem8.py with the account's own API key. A job's day is its `date` ("the date the job was created or scheduled"), and
the day it was finished is `completion_date` for a job whose `status` is Completed. A record with `active` 0 is a deleted one and is not counted. Field names are
those of developer.servicem8.com's job reference; the connector was built and tested against the stand-in server in servicem8_fake.py.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.orchestration.servicem8 import DEFAULT_BASE, ServiceM8Client

from .field_service import JobCounter, call, operator_address

SUPPORTED = frozenset({"sm8_jobs_created", "sm8_jobs_completed"})


def _day(value: Any) -> date | None:
    """The date at the start of `YYYY-MM-DD[ HH:MM:SS]`; an empty or all zero one is no date."""
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


class ServiceM8Connector(JobCounter):
    platform = "servicem8"
    supported_metrics = SUPPORTED
    what = "ServiceM8"
    created_key, completed_key = "sm8_jobs_created", "sm8_jobs_completed"

    def __init__(self, *, api_key: str, account_name: str | None = None, **client_options: Any):
        client_options.setdefault("base_url", operator_address("SERVICEM8_BASE_URL", DEFAULT_BASE))
        self._client = ServiceM8Client(api_key=api_key, **client_options)
        self._name = account_name or "ServiceM8 account"

    @property
    def external_account(self) -> str:
        return self._name

    async def verify(self) -> str:
        await call(self.what, lambda: next(iter(self._client.list_all("job", page_size=1)), None))
        return "a ServiceM8 account"

    def _jobs(self):
        return self._client.list_all("job")

    def _days(self, job: dict[str, Any]) -> tuple[date | None, date | None]:
        if str(job.get("active", 1)) == "0":
            return None, None
        return _day(job.get("date")), _day(job.get("completion_date")) if job.get("status") == "Completed" else None
