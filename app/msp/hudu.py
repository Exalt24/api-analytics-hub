"""Hudu API client: companies, and a company's assets and knowledge base articles.

Sources. Hudu's help article "REST API" (https://support.hudu.com/hc/en-us/articles/11422780787735-REST-API) gives the `x-api-key` header, the
`/api/v1` paths, `?page=`, 25 results a page and 300 requests a minute. The full reference sits inside each customer's own instance, so the response
envelopes (`companies`, `assets`, `articles`), the `page_size`, `name` and `company_id` parameters and the field names come from Hudu's own Python
client (https://github.com/Hudu-Technologies-Inc/hudu-magic, read at commit c63777f). Tested against the stand-in server in `fakes.py`. It has not
called a Hudu instance.

Pages are walked until an empty one, as Hudu's client does, so a server that ignores `page_size` still gives every record. A key that has expired
answers 401, and a key cannot be refreshed, so that is reported at once.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.connectors.base import AuthRevoked, UpstreamBroken
from app.connectors.common import Retrier
from app.crypto import Secret
from app.msp.transport import MAX_PAGES, classifier, json_object, rows_of, text, whole

VENDOR = "Hudu"
_classify = classifier(VENDOR)


@dataclass(frozen=True)
class Company:
    id: int
    name: str
    phone: str


@dataclass(frozen=True)
class Asset:
    id: int
    company_id: int
    name: str
    serial: str


@dataclass(frozen=True)
class Article:
    id: int
    company_id: int
    name: str


class HuduClient:
    def __init__(self, *, base_url: str, api_key: str, page_size: int = 25,
                 client: httpx.AsyncClient | None = None, retrier: Retrier | None = None):
        if not base_url or not api_key:
            raise ValueError("give the Hudu address and an API key")
        if page_size < 1:
            raise ValueError("page_size must be at least 1")
        self.page_size = page_size
        self._key = Secret(api_key)
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._retrier = retrier or Retrier()

    def __repr__(self) -> str:
        return "HuduClient(base_url=%r)" % self._base

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _all(self, resource: str, params: dict[str, Any]) -> list[dict]:
        found: dict[int, dict] = {}
        for page in range(1, MAX_PAGES + 1):
            query = dict(params, page=page, page_size=self.page_size)
            response, _, _ = await self._retrier.run(
                lambda: self._client.get("%s/api/v1/%s" % (self._base, resource), params=query,
                                         headers={"x-api-key": self._key.reveal(), "Accept": "application/json"}), _classify)
            if response.status_code == 401:
                raise AuthRevoked("Hudu rejected the API key (HTTP 401): it is wrong or has expired")
            rows = rows_of(json_object(response, VENDOR), resource, VENDOR)
            if not rows:
                return list(found.values())
            before = len(found)
            for row in rows:
                found[whole(row.get("id"), "an id in %s" % resource)] = row
            if len(found) == before:
                raise UpstreamBroken("Hudu %s pages do not advance" % resource)
        raise UpstreamBroken("Hudu %s pages do not end" % resource)

    async def companies(self, *, name: str | None = None) -> list[Company]:
        rows = await self._all("companies", {"name": name} if name else {})
        return [Company(row["id"], text(row.get("name")), text(row.get("phone_number"))) for row in rows]

    async def _of_company(self, resource: str, company_id: int) -> list[dict]:
        rows = await self._all(resource, {"company_id": company_id})
        # One client's documentation must never be attached to another client's ticket, so the server's filter is checked.
        if any(row.get("company_id") != company_id for row in rows):
            raise UpstreamBroken("Hudu returned %s of another company" % resource)
        return rows

    async def assets(self, company_id: int) -> list[Asset]:
        return [Asset(row["id"], company_id, text(row.get("name")), text(row.get("primary_serial")))
                for row in await self._of_company("assets", company_id)]

    async def articles(self, company_id: int) -> list[Article]:
        return [Article(row["id"], company_id, text(row.get("name"))) for row in await self._of_company("articles", company_id)]
