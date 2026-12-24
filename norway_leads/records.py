"""Turns one register entity into a lead record, or says why it is not one."""
from __future__ import annotations

from typing import Any

from norway_leads.normalize import email_address, name_key, split_phones
from norway_leads.trades import mentioned_trades, trade_for

#: Organisation forms that trade. Associations, housing co-operatives, public bodies, foundations and bankrupt estates (KBO) are left out.
BUSINESS_FORMS = frozenset({"AS", "ASA", "ENK", "ANS", "DA", "NUF", "SA", "BA", "KS"})
ENTITY_LINK = "https://data.brreg.no/enhetsregisteret/api/enheter/{}"
LOOKUP_LINK = "https://virksomhet.brreg.no/nb/oppslag/enheter/{}"

#: (field in the register, reason). A true or present value means the business is not active.
INACTIVE_SIGNS = (
    ("slettedato", "dissolved"),
    ("konkurs", "bankrupt"),
    ("underUtenlandskInsolvensbehandlingDato", "bankrupt"),
    ("underTvangsavviklingEllerTvangsopplosning", "forced_dissolution"),
    ("tvangsopplostPgaManglendeDagligLederDato", "forced_dissolution"),
    ("tvangsopplostPgaManglendeRegnskapDato", "forced_dissolution"),
    ("tvangsopplostPgaManglendeRevisorDato", "forced_dissolution"),
    ("tvangsopplostPgaMangelfulltStyreDato", "forced_dissolution"),
    ("tvangsavvikletPgaManglendeSlettingDato", "forced_dissolution"),
    ("underAvvikling", "winding_up"),
)


def inactive_reason(entity: dict[str, Any]) -> str:
    return next((reason for field, reason in INACTIVE_SIGNS if entity.get(field)), "")


def build_record(entity: dict[str, Any], *, checked: str, source: str) -> tuple[dict[str, Any] | None, str]:
    """(record, "") for a lead, or (None, reason). `checked` is the date the data was read."""
    form = (entity.get("organisasjonsform") or {}).get("kode", "")
    if form not in BUSINESS_FORMS:
        return None, "not_a_business"
    reason = inactive_reason(entity)
    if reason:
        return None, reason

    codes = [entity[key] for key in ("naeringskode1", "naeringskode2", "naeringskode3") if entity.get(key)]
    trade, matched_on = trade_for([code.get("kode", "") for code in codes])
    website = (entity.get("hjemmeside") or "").strip()
    if not trade and website:
        return None, "has_website_not_a_trade"

    phones, unreadable = split_phones(entity.get("mobil"), entity.get("telefon"))
    address = entity.get("forretningsadresse") or entity.get("postadresse") or {}
    org_number = entity["organisasjonsnummer"]
    name = (entity.get("navn") or "").strip()
    accounts = str(entity.get("sisteInnsendteAarsregnskap") or "")
    return {
        "org_number": org_number,
        "name": name,
        "name_key": name_key(name),
        "org_form": form,
        "list": "A" if trade else "B",
        "trade": trade,
        "trade_match": matched_on,
        "mentioned": mentioned_trades(" ".join([name, *(entity.get("aktivitet") or [])])) if trade else "",
        "industry_code": codes[0].get("kode", "") if codes else "",
        "industry": codes[0].get("beskrivelse", "") if codes else "",
        "services": "; ".join(f"{code.get('kode', '')} {code.get('beskrivelse', '')}".strip() for code in codes),
        "municipality": address.get("kommune", ""),
        "mobile": next((digits for digits, kind in phones if kind == "mobile"), ""),
        "other_phone": next((digits for digits, kind in phones if kind != "mobile"), ""),
        "phones": " ".join(digits for digits, _ in phones),
        "unreadable_phones": unreadable,
        "email": email_address(entity.get("epostadresse")),
        "website": website,
        "website_status": "registered" if website else "not checked",
        "website_evidence": "",
        "source_link": ENTITY_LINK.format(org_number),
        "lookup_link": LOOKUP_LINK.format(org_number),
        "accounts_year": int(accounts) if accounts.isdigit() else None,
        "employees": entity.get("antallAnsatte"),
        "has_employees": int(bool(entity.get("harRegistrertAntallAnsatte"))),
        "vat_registered": int(bool(entity.get("registrertIMvaregisteret"))),
        "date_checked": checked,
        "source": source,
    }, ""
