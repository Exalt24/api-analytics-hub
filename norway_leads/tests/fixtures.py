"""Made-up register entities and a stand-in register. Nothing here is a real business, number or address."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import httpx

ROOFING = ("43.410", "Takarbeid")
CONSULTING = ("70.200", "Bedriftsrådgivning")


def entity(number: int, name: str = "", *, codes=(ROOFING,), form: str = "AS", mobile: str = "", phone: str = "", email: str = "",
           website: str = "", municipality: str = "EKSEMPELVIK", accounts: str | None = "2025", vat: bool = True, **extra) -> dict:
    org = f"999{number:06d}"
    item = {
        "organisasjonsnummer": org, "navn": name or f"EKSEMPEL {number} AS", "organisasjonsform": {"kode": form},
        "forretningsadresse": {"kommune": municipality}, "konkurs": False, "underAvvikling": False,
        "underTvangsavviklingEllerTvangsopplosning": False, "registrertIMvaregisteret": vat, "harRegistrertAntallAnsatte": False,
    }
    for index, (code, text) in enumerate(codes, 1):
        item[f"naeringskode{index}"] = {"kode": code, "beskrivelse": text}
    for key, value in (("mobil", mobile), ("telefon", phone), ("epostadresse", email), ("hjemmeside", website),
                       ("sisteInnsendteAarsregnskap", accounts)):
        if value:
            item[key] = value
    return {**item, **extra}


def bulk_file(path: Path, entities: list[dict]) -> Path:
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(entities, handle, ensure_ascii=False)
    return path


class FakeRegister:
    """The change feed and the entity endpoints, answering like the real ones for the calls this tool makes."""

    def __init__(self) -> None:
        self.entities: dict[str, dict] = {}
        self.events: list[dict] = []
        self.failures: list[int] = []       # statuses to answer with before anything else
        self.hidden_from_search: set[str] = set()
        self.requests: list[httpx.Request] = []

    def change(self, item: dict, kind: str = "Endring") -> None:
        org = item["organisasjonsnummer"]
        if kind in ("Sletting", "Fjernet"):
            self.entities.pop(org, None)
        else:
            self.entities[org] = item
        self.events.append({"oppdateringsid": len(self.events) + 1, "organisasjonsnummer": org, "endringstype": kind})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.failures:
            return httpx.Response(self.failures.pop(0))
        path, query = request.url.path, request.url.params
        if path.endswith("/oppdateringer/enheter"):
            start = int(query.get("oppdateringsid", 1))
            page = [event for event in self.events if event["oppdateringsid"] >= start][:int(query["size"])]
            return httpx.Response(200, json={"_embedded": {"oppdaterteEnheter": page}} if page else {})
        if path.endswith("/enheter"):
            wanted = query["organisasjonsnummer"].split(",")
            found = [self.entities[org] for org in wanted if org in self.entities and org not in self.hidden_from_search]
            return httpx.Response(200, json={"_embedded": {"enheter": found}} if found else {})
        org = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=self.entities[org]) if org in self.entities else httpx.Response(410)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))
