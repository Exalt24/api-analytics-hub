"""A2P 10DLC compliance for a multi-tenant SMS platform: who may send from which number, to whom, and how many.

Written from Twilio's A2P 10DLC overview page (read 2026-12-14) and the TCPA calling-hours rule; tested on made up tenants. It decides; it does
not register anything with The Campaign Registry, because that is a vendor API (Twilio's ISV registration API, or an aggregator's) and was never called.

The model, in the vendor's own terms:

  tenant -> Brand (who is sending) -> Campaign (what and why, with opt-in, opt-out and help text) -> sending Number

Rules the gate enforces on every send, in this order, and the first failure is the answer:

  1. The sending number belongs to the tenant that is sending.
  2. The number is linked to a Campaign, the Campaign is APPROVED and its Brand is VERIFIED. Traffic to a US number from an unregistered 10DLC
     number is refused here, because the carriers filter it and charge a surcharge for it (Twilio's page says both).
  3. The recipient has not opted out (STOP and its synonyms) from this number or any number of its campaign, and has a recorded opt-in for this
     campaign. A STOP holds for the whole campaign, and still holds after the number it was sent to is taken off it.
  4. A marketing campaign does not text a recipient before 8 a.m. or after 9 p.m. in the recipient's own time zone (the TCPA calling-hours rule).
  5. The brand's daily segment cap is not exceeded. A Sole Proprietor brand and a Low-Volume Standard brand have fixed daily caps on the vendor's page;
     a Standard brand's cap depends on its Trust Score and is configuration, never a number invented here.

Brand limits copied from the vendor page: a Sole Proprietor brand has one campaign; a Low-Volume Standard and a Standard brand have up to five; a tax id
may register up to five Standard or Low-Volume Standard brands.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from enum import Enum
from typing import Mapping
from zoneinfo import ZoneInfo

from . import segments

STOP_WORDS = frozenset({"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "OPTOUT", "OPT OUT"})
START_WORDS = frozenset({"START", "YES", "UNSTOP"})
HELP_WORDS = frozenset({"HELP", "INFO"})
#: A reply holding one of these among other words is not obeyed by itself ("stop by at five" is no opt-out); it is marked for a person to read.
_MAY_ASK_TO_STOP = re.compile(r"\b(STOP(ALL|PED|PING)?|UNSUBSCRIBE|CANCEL|QUIT|REVOKE|OPTOUT|OPT OUT|(DO NOT|DON ?T) (TEXT|MESSAGE|SMS|CONTACT)|"
                              r"(REMOVE|DELETE|TAKE) (ME|MY NUMBER)|TAKE (ME |US )?OFF|LOSE MY NUMBER|LEAVE (ME|US) ALONE|WRONG (NUMBER|PERSON)|NOT INTERESTED|"
                              r"NO (MORE|FURTHER) (OF )?(THESE )?(TEXTS?|MESSAGES?|SMS))\b")

QUIET_START_HOUR, QUIET_END_HOUR = 8, 21  # allowed from 08:00 up to, not including, 21:00 local
#: In place of a sending number: the person asked, by phone or mail, to be texted by none of them.
EVERY_NUMBER = "*"


def said(text: str) -> str:
    """The words of a reply as one keyword is compared: no punctuation around or between them, one space, capitals."""
    return " ".join(re.findall(r"\w+", text or "")).upper()


def may_ask_to_stop(text: str) -> bool:
    return bool(_MAY_ASK_TO_STOP.search(said(text)))


class BrandType(Enum):
    SOLE_PROPRIETOR = "sole_proprietor"
    LOW_VOLUME_STANDARD = "low_volume_standard"
    STANDARD = "standard"


#: From the vendor page: (campaigns per brand, daily segments to T-Mobile, daily segments across all US carriers). None = depends on the Trust Score.
BRAND_LIMITS: Mapping[BrandType, tuple[int, int | None, int | None]] = {
    BrandType.SOLE_PROPRIETOR: (1, 1000, 3000),
    BrandType.LOW_VOLUME_STANDARD: (5, 2000, 6000),
    BrandType.STANDARD: (5, None, None),
}
BRANDS_PER_TAX_ID = 5
TYPE_WORDS = {BrandType.SOLE_PROPRIETOR: "Sole proprietor", BrandType.LOW_VOLUME_STANDARD: "Low volume", BrandType.STANDARD: "Standard"}


class Status(Enum):
    PENDING = "pending"
    VERIFIED = "verified"       # a brand
    APPROVED = "approved"       # a campaign
    REJECTED = "rejected"
    SUSPENDED = "suspended"


class ComplianceError(Exception):
    """A registration rule was broken (too many campaigns, a tax id over its limit, a number already linked)."""


@dataclass
class Brand:
    tenant_id: str
    brand_id: str
    type: BrandType
    tax_id: str | None = None
    status: Status = Status.PENDING
    #: Daily all-carrier segment cap for a Standard brand, set from its Trust Score by whoever registers it. Never defaulted.
    standard_daily_cap: int | None = None


@dataclass
class Campaign:
    tenant_id: str
    campaign_id: str
    brand_id: str
    use_case: str
    marketing: bool
    opt_out_reply: str
    help_reply: str
    status: Status = Status.PENDING


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    segments: int = 0

    def __bool__(self) -> bool:
        return self.allowed


@dataclass
class Registry:
    """The tenant-keyed registry. Every lookup takes the tenant id, so one tenant can never read or send through another's brand, campaign or number."""
    brands: dict[tuple[str, str], Brand] = field(default_factory=dict)
    campaigns: dict[tuple[str, str], Campaign] = field(default_factory=dict)
    numbers: dict[str, tuple[str, str]] = field(default_factory=dict)          # e164 -> (tenant_id, campaign_id)
    opt_ins: dict[tuple[str, str, str], datetime] = field(default_factory=dict)  # (tenant, campaign, recipient) -> when
    opt_outs: set[tuple[str, str, str]] = field(default_factory=set)             # (tenant, sending number, recipient)
    campaign_stops: set[tuple[str, str, str]] = field(default_factory=set)       # (tenant, campaign, recipient)
    used: dict[tuple[str, str, str], int] = field(default_factory=dict)          # (tenant, brand, UTC date) -> segments

    # -- registration
    def add_brand(self, brand: Brand) -> None:
        key = (brand.tenant_id, brand.brand_id)
        if key in self.brands:
            raise ComplianceError("brand %s already exists" % brand.brand_id)
        if brand.type is BrandType.SOLE_PROPRIETOR and brand.tax_id:
            raise ComplianceError("a Sole Proprietor brand has no tax id")
        if brand.type is not BrandType.SOLE_PROPRIETOR:
            if not brand.tax_id:
                raise ComplianceError("a Standard or Low-Volume Standard brand needs a tax id")
            same = [b for b in self.brands.values() if b.tax_id == brand.tax_id and b.type is not BrandType.SOLE_PROPRIETOR]
            if len(same) >= BRANDS_PER_TAX_ID:
                raise ComplianceError("a tax id may register up to %d Standard or Low-Volume Standard brands" % BRANDS_PER_TAX_ID)
        self.brands[key] = brand

    def add_campaign(self, campaign: Campaign) -> None:
        brand = self.brands.get((campaign.tenant_id, campaign.brand_id))
        if brand is None:
            raise ComplianceError("no such brand for this tenant")
        limit = BRAND_LIMITS[brand.type][0]
        have = sum(1 for c in self.campaigns.values() if c.tenant_id == campaign.tenant_id and c.brand_id == campaign.brand_id)
        if have >= limit:
            raise ComplianceError("a %s brand may register %d campaign(s)" % (TYPE_WORDS[brand.type], limit))
        if not campaign.opt_out_reply.strip() or not campaign.help_reply.strip():
            raise ComplianceError("a campaign needs its opt-out and help replies")
        self.campaigns[(campaign.tenant_id, campaign.campaign_id)] = campaign

    def link_number(self, tenant_id: str, campaign_id: str, e164: str) -> None:
        if (tenant_id, campaign_id) not in self.campaigns:
            raise ComplianceError("no such campaign for this tenant")
        if e164 in self.numbers:
            raise ComplianceError("number %s is already linked to a campaign" % e164)
        self.numbers[e164] = (tenant_id, campaign_id)

    def change_brand(self, brand: Brand) -> None:
        """A registered brand under new details, held to the rules a new one is, and to its new type's number of campaigns."""
        key = (brand.tenant_id, brand.brand_id)
        earlier = self.brands.pop(key)
        try:
            self.add_brand(brand)
            limit = BRAND_LIMITS[brand.type][0]
            if sum(1 for c in self.campaigns.values() if c.tenant_id == brand.tenant_id and c.brand_id == brand.brand_id) > limit:
                raise ComplianceError("a %s brand may register %d campaign(s)" % (TYPE_WORDS[brand.type], limit))
        except ComplianceError:
            self.brands[key] = earlier
            raise

    def change_campaign(self, campaign: Campaign) -> None:
        key = (campaign.tenant_id, campaign.campaign_id)
        earlier = self.campaigns.pop(key)
        try:
            self.add_campaign(campaign)
        except ComplianceError:
            self.campaigns[key] = earlier
            raise

    def record_opt_in(self, tenant_id: str, campaign_id: str, recipient: str, when: datetime) -> None:
        self.opt_ins[(tenant_id, campaign_id, recipient)] = when

    # -- inbound keywords
    def handle_inbound(self, tenant_id: str, sending_number: str, sender: str, text: str) -> str | None:
        """A person replied to one of our numbers. STOP records an opt-out, START and its synonyms undo it, HELP gets the campaign's help text.
        Returns the automatic reply to send, or None. A keyword is the WHOLE message in any case, the way carriers read it."""
        owner = self.numbers.get(sending_number)
        if owner is None or owner[0] != tenant_id:
            return None
        campaign = self.campaigns[owner]
        word = said(text)
        key = (tenant_id, sending_number, sender)
        if word in STOP_WORDS:
            self.opt_outs.add(key)
            self.campaign_stops.add((tenant_id, owner[1], sender))
            return campaign.opt_out_reply
        if word in START_WORDS:
            for number in [n for n, linked in self.numbers.items() if linked == owner]:
                self.opt_outs.discard((tenant_id, number, sender))
            self.campaign_stops.discard((tenant_id, owner[1], sender))
            self.opt_outs.discard((tenant_id, EVERY_NUMBER, sender))
            return None
        if word in HELP_WORDS:
            return campaign.help_reply
        return None

    # -- the gate
    def stopped(self, tenant_id: str, from_number: str, to_number: str) -> bool:
        """Whether this person asked to stop: this number, any number of its campaign, the campaign itself, or every number."""
        owner = self.numbers[from_number]
        if (tenant_id, owner[1], to_number) in self.campaign_stops or (tenant_id, EVERY_NUMBER, to_number) in self.opt_outs:
            return True
        return any((tenant_id, n, to_number) in self.opt_outs for n, linked in self.numbers.items() if linked == owner)
    def check_send(self, tenant_id: str, from_number: str, to_number: str, text: str, *, now: datetime, recipient_tz: str | None) -> Decision:
        owner = self.numbers.get(from_number)
        if owner is None or owner[0] != tenant_id:
            return Decision(False, "number_not_owned")
        campaign = self.campaigns[owner]
        brand = self.brands[(tenant_id, campaign.brand_id)]
        us_destination = to_number.startswith("+1")
        if us_destination and (campaign.status is not Status.APPROVED or brand.status is not Status.VERIFIED):
            return Decision(False, "campaign_not_approved" if campaign.status is not Status.APPROVED else "brand_not_verified")
        if self.stopped(tenant_id, from_number, to_number):
            return Decision(False, "opted_out")
        if (tenant_id, campaign.campaign_id, to_number) not in self.opt_ins:
            return Decision(False, "no_opt_in")
        if campaign.marketing:
            if recipient_tz is None:
                return Decision(False, "no_recipient_time_zone")
            local = now.astimezone(ZoneInfo(recipient_tz))
            if not QUIET_START_HOUR <= local.hour < QUIET_END_HOUR:
                return Decision(False, "quiet_hours")
        needed = segments.count(text)
        cap = self._daily_cap(brand)
        if us_destination and cap is not None:
            day = now.astimezone(timezone.utc).date().isoformat()
            if self.used.get((tenant_id, brand.brand_id, day), 0) + needed > cap:
                return Decision(False, "daily_cap", needed)
        return Decision(True, "ok", needed)

    def record_sent(self, tenant_id: str, from_number: str, to_number: str, n_segments: int, *, now: datetime) -> None:
        """Count segments that the provider accepted. Called after acceptance, so a refused send never uses up the day's cap."""
        owner = self.numbers[from_number]
        if owner[0] != tenant_id:
            raise ComplianceError("number not owned by this tenant")
        brand_id = self.campaigns[owner].brand_id
        if to_number.startswith("+1"):
            day = now.astimezone(timezone.utc).date().isoformat()
            key = (tenant_id, brand_id, day)
            self.used[key] = self.used.get(key, 0) + n_segments

    @staticmethod
    def _daily_cap(brand: Brand) -> int | None:
        fixed = BRAND_LIMITS[brand.type][2]
        return fixed if fixed is not None else brand.standard_daily_cap
