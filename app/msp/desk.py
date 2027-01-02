"""The open HaloPSA tickets, each with the client's Hudu record and the caller's Yeastar extension and last call.

The three systems share no key, so the joins are by the two things both sides hold: the company name (HaloPSA client to Hudu company) and the
email address (HaloPSA user to PBX extension), both compared without regard to case. A match that is missing or not unique is left empty and said so
in `gaps`: nothing is attached on a guess.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from app.connectors.base import UpstreamBroken
from app.msp.halopsa import HaloPSAClient, Ticket, User
from app.msp.hudu import Article, Asset, Company, HuduClient
from app.msp.yeastar import Call, Extension, YeastarClient


@dataclass(frozen=True)
class TicketContext:
    ticket: Ticket
    caller: User | None
    company: Company | None
    assets: tuple[Asset, ...]
    articles: tuple[Article, ...]
    extension: Extension | None
    last_call: Call | None
    gaps: tuple[str, ...]


def _same(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


async def open_ticket_context(halo: HaloPSAClient, hudu: HuduClient, pbx: YeastarClient,
                              *, client_id: int | None = None) -> list[TicketContext]:
    tickets = await halo.open_tickets(client_id=client_id)
    if not tickets:
        return []
    extensions = await pbx.extensions()
    calls = await pbx.calls()
    records: dict[str, tuple[Company | None, tuple[Asset, ...], tuple[Article, ...], str]] = {}
    users: dict[int, User | None] = {}
    contexts = []
    for ticket in tickets:
        gaps: list[str] = []
        name = ticket.client_name.strip()
        if name.casefold() not in records:
            matches = [c for c in await hudu.companies(name=name) if _same(c.name, name)] if name else []
            if len(matches) == 1:
                company = matches[0]
                records[name.casefold()] = (company, tuple(await hudu.assets(company.id)), tuple(await hudu.articles(company.id)), "")
            else:
                why = "no Hudu company has this name" if not matches else "%d Hudu companies have this name" % len(matches)
                records[name.casefold()] = (None, (), (), why)
        company, assets, articles, why = records[name.casefold()]
        if why:
            gaps.append(why)

        caller = None
        if ticket.user_id is not None and ticket.user_id > 0:
            if ticket.user_id not in users:
                try:
                    users[ticket.user_id] = await halo.user(ticket.user_id)
                except UpstreamBroken as exc:
                    if getattr(exc, "status", None) != 404:
                        raise
                    users[ticket.user_id] = None    # deleted since the ticket was raised: one such ticket must not hide the rest
            caller = users[ticket.user_id]
            if caller is None:
                gaps.append("the ticket's user is no longer in HaloPSA")
        else:
            gaps.append("the ticket names no user")

        extension = None
        if caller is not None:
            found = [e for e in extensions if caller.email and _same(e.email, caller.email)]
            if len(found) == 1:
                extension = found[0]
            else:
                gaps.append("no extension has the caller's email" if not found else "%d extensions share the caller's email" % len(found))
        last_call = None
        if extension is not None and extension.number:
            theirs = [c for c in calls if extension.number in (c.from_number, c.to_number)]
            last_call = max(theirs, key=lambda c: c.at, default=None)
        contexts.append(TicketContext(ticket, caller, company, assets, articles, extension, last_call, tuple(gaps)))
    return contexts


def as_record(context: TicketContext) -> dict:
    """Plain values only, for JSON."""
    record = asdict(context)
    if context.last_call is not None:
        record["last_call"]["at"] = context.last_call.at.isoformat()
    return record
