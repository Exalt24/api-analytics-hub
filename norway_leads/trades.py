"""Trades and local services to industry codes.

The register's codes are SN2025 (the Norwegian NACE Rev. 2.1), not SN2007: in the bulk file 43.910 is masonry and roofing is 43.410. Each
code below was read from that file with its own text. The code decides who is in list A, and `trade` says only what the code's text says.
Several wanted trades have no code of their own (window cleaning, bathrooms, solar, garage doors, sun protection, tree felling, pest
control), so a business is marked with those only when its own register name or activity text names the work (`mentioned`).
"""
from __future__ import annotations

import re
from collections.abc import Sequence

#: code -> (the register's text for it, the trade label)
TRADE_CODES: dict[str, tuple[str, str]] = {
    "02.400": ("Tjenester tilknyttet skogbruk", "forestry services"),
    "37.000": ("Oppsamling og behandling av avløpsvann", "sewage and drains"),
    "41.000": ("Oppføring av bygninger", "construction"),
    "42.110": ("Bygging av veier og motorveier", "road building"),
    "42.210": ("Bygging av vann- og kloakkanlegg", "water and sewer lines"),
    "43.120": ("Grunnarbeid", "excavation"),
    "43.210": ("Elektrisk installasjonsarbeid", "electrical"),
    "43.221": ("Rørleggerarbeid", "plumbing"),
    "43.222": ("Kuldeanlegg-, varmepumpearbeid og installasjon av peiser", "refrigeration, heat pumps and fireplaces"),
    "43.223": ("Ventilasjonsarbeid", "ventilation"),
    "43.240": ("Annet installasjonsarbeid", "other installation"),
    "43.320": ("Snekkerarbeid", "carpentry"),
    "43.330": ("Gulvlegging og tapetsering", "flooring and wall covering"),
    "43.340": ("Maler- og glassarbeid", "painting and glazing"),
    "43.350": ("Annen ferdiggjøring av bygninger", "building finishing"),
    "43.410": ("Takarbeid", "roofing"),
    "43.420": ("Annen spesialisert byggevirksomhet i forbindelse med oppføring av bygninger", "specialised building work"),
    "43.910": ("Murerarbeid", "masonry"),
    "43.990": ("Annen spesialisert bygge- og anleggsvirksomhet ikke nevnt annet sted", "specialised construction"),
    "49.420": ("Flyttetransport", "moving"),
    "81.210": ("Rengjøring av bygninger", "cleaning"),
    "81.220": ("Utvendig rengjøring av bygninger og industriell rengjøring", "exterior and industrial cleaning"),
    "81.230": ("Annen rengjøringsvirksomhet og snømåking", "other cleaning and snow clearing"),
    "81.300": ("Beplantning av hager og parkanlegg", "landscaping"),
}

#: trade -> words that name it in a Norwegian company name or activity text
MENTIONS: dict[str, re.Pattern] = {trade: re.compile(words, re.I) for trade, words in {
    "roof and exterior cleaning": r"takvask|takrens|takfornying|fasadevask|fasaderens",
    "window cleaning": r"vindusvask|vinduspuss|vinduspolering",
    "drainage": r"drenering|drensarbeid",
    "tiling": r"flislegg|flisarbeid",
    "bathroom": r"baderom|bad(?:e)?renover",
    "heat pumps": r"varmepumpe",
    "solar": r"solcelle|solpanel|solenergi",
    "tree removal": r"trefelling|trepleie|arborist|felling av tr",
    "pest control": r"skadedyr",
    "paving": r"belegningsstein|steinlegg|brostein|asfaltlegg|asfaltering|asfaltarbeid",
    "garage doors": r"garasjeport",
    "sun protection": r"solskjerm|markise|persienne",
}.items()}


def trade_for(codes: Sequence[str]) -> tuple[str, str]:
    """(the labels of every trade code among `codes`, "primary" or "secondary"), or two empty strings."""
    matched = [code for code in codes if code in TRADE_CODES]
    if not matched:
        return "", ""
    labels = dict.fromkeys(TRADE_CODES[code][1] for code in matched)
    return "; ".join(labels), "primary" if codes[0] in TRADE_CODES else "secondary"


def mentioned_trades(text: str) -> str:
    return "; ".join(trade for trade, pattern in MENTIONS.items() if pattern.search(text))
