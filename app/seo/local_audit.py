"""A local SEO audit from three inputs a person can export: the Google Business Profile fields, the business's own web page, and a citations list, plus a review-dates file.

WHAT IT CHECKS.
  GBP completeness   a weighted checklist over the profile fields (name, primary and extra categories, phone, address, hours for all seven days, website, description length, services,
                     attributes, photo count, opening date). It returns a score out of 100, what is missing and what is present but thin.
  NAP consistency    the business name, address and phone as the profile gives them, compared with the same three on the site (JSON-LD LocalBusiness first, then `tel:` links and `<address>`) and with
                     every row of the citations list. A value that differs only in formatting ("(604) 555-0142" and "604.555.0142", "St." and "Street") is reported as a formatting difference; a different
                     number, street or name is a mismatch.
  Review velocity    from a file of review dates (and optionally stars): reviews in the last 30, 90 and 365 days, the last 90 days against the 90 before, days since the last review, the count in each of the
                     last twelve months, the average stars of the last 90 days and the number of low ratings, and a comparison with a competitor's file when one is given.

WHAT IT DOES NOT DO. It does not read Google, the Map Pack or any directory live: the profile, the citations and the review dates are files the caller gives it (a Business Profile export, a
citation tool's CSV, a review export). It does not rank anything. The checks are mechanical, so a business whose name is written two legitimate ways is flagged for a person to decide.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Sequence

from app.seo.html_scan import Page, scan

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# (key, label, weight): the weights add to 100
CHECKLIST = (
    ("name", "Business name", 10), ("primary_category", "Primary category", 12), ("additional_categories", "Extra categories", 6), ("phone", "Phone", 8),
    ("address", "Address", 10), ("hours", "Hours for all seven days", 10), ("website", "Website link", 6), ("description", "Description of 250 to 750 characters", 8),
    ("services", "Services (three or more)", 8), ("attributes", "Attributes", 4), ("photos", "Photos (ten or more)", 10), ("opening_date", "Opening date", 3), ("reviews_reply", "Reply to reviews", 5),
)
assert sum(w for _k, _l, w in CHECKLIST) == 100

ABBREVIATIONS = {"st": "street", "ave": "avenue", "av": "avenue", "rd": "road", "blvd": "boulevard", "dr": "drive", "ln": "lane", "ct": "court", "hwy": "highway", "pkwy": "parkway",
                 "pl": "place", "sq": "square", "n": "north", "s": "south", "e": "east", "w": "west", "ste": "suite", "fl": "floor"}
COMPANY_SUFFIXES = {"llc", "inc", "ltd", "co", "corp", "corporation", "company", "limited", "the"}


# ------------------------------------------------------------------------------------------------------- normal forms

def normalize_phone(value: str) -> str:
    """The digits of a phone number without a leading country code of 1 or 63 and without an extension. '+1 (604) 555-0142 ext 5' and '604.555.0142' give the same string."""
    value = re.sub(r"(?i)\s*(?:ext(?:ension)?\.?|x)\s*\d{1,6}\s*$", "", value or "")
    digits = re.sub(r"\D", "", value)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("63"):
        digits = digits[2:]
    return digits


def normalize_address(value: str) -> str:
    """Lower case, no punctuation, street words spelled in full, a suite or unit number kept as a word. '123 Main St., Ste 4' and '123 main street suite 4' agree."""
    text = re.sub(r"[#.,;:]", " ", (value or "").lower().replace("&", " and "))
    words = [ABBREVIATIONS.get(w, w) for w in text.split()]
    return " ".join(words)


def normalize_name(value: str) -> str:
    text = re.sub(r"[^a-z0-9 ]", " ", (value or "").lower().replace("&", " and "))
    return " ".join(w for w in text.split() if w not in COMPANY_SUFFIXES)


def _address_text(profile_address: Any) -> str:
    if isinstance(profile_address, str):
        return profile_address
    if not isinstance(profile_address, dict):
        return ""
    parts = [profile_address.get(k, "") for k in ("street", "unit", "city", "region", "postal")]
    return " ".join(p for p in parts if p)


@dataclass(frozen=True)
class Nap:
    name: str
    address: str
    phone: str
    source: str


def nap_from_profile(profile: dict) -> Nap:
    return Nap(str(profile.get("name", "")), _address_text(profile.get("address")), str(profile.get("phone", "")), "profile")


def _walk(node: Any) -> Iterable[dict]:
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        yield node
        for value in node.values():
            if isinstance(value, (list, dict)):
                yield from _walk(value)


def nap_from_page(page: Page, source: str = "site") -> Nap:
    """The name, address and phone a page states: a JSON-LD block of a LocalBusiness type first; the `tel:` links and `<address>` text where it gives none."""
    for node in _walk(page.jsonld):
        types = node.get("@type")
        types = types if isinstance(types, list) else [types]
        if any(isinstance(t, str) and ("LocalBusiness" in t or t.endswith("Contractor") or t in ("Store", "Dentist", "Plumber", "Roofer", "RoofingContractor")) for t in types):
            addr = node.get("address") or {}
            if isinstance(addr, dict):
                addr_text = " ".join(str(addr.get(k, "")) for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode")).strip()
            else:
                addr_text = str(addr)
            return Nap(str(node.get("name", "")), addr_text, str(node.get("telephone", "")), source)
    name = page.h1[0] if page.h1 else page.title
    return Nap(name, page.address_text[0] if page.address_text else "", page.tel_links[0] if page.tel_links else "", source)


def _rows(csv_text: str) -> list[dict[str, str]]:
    """The rows that hold something, keys in lower case. Excel's "CSV UTF-8" starts with a mark that would otherwise be part of the first column's name."""
    rows = ({(k or "").strip().lower(): str(v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff"))))
    return [r for r in rows if any(r.values())]


def nap_from_citations(csv_text: str) -> list[Nap]:
    """Rows of `source,name,address,phone` (a header row names the columns; extra columns are ignored)."""
    out = []
    for r in _rows(csv_text):
        out.append(Nap(r.get("name", ""), r.get("address", ""), r.get("phone", ""), r.get("source") or r.get("site") or r.get("url") or "citation"))
    return out


# ------------------------------------------------------------------------------------------------------- GBP completeness

def gbp_completeness(profile: dict) -> dict:
    """Score the profile against CHECKLIST. `missing` are fields with nothing; `thin` are present but under the usual floor."""
    def present(key: str) -> tuple[bool, str]:
        v = profile.get(key)
        if key == "address":
            a = profile.get("address")
            ok = bool(_address_text(a).strip()) and (not isinstance(a, dict) or all(a.get(k) for k in ("street", "city", "postal")))
            return ok, "street, city and postal code are needed" if not ok else ""
        if key == "hours":
            hours = profile.get("hours") or {}
            days = [d for d in DAYS if str(hours.get(d, "")).strip()]
            return len(days) == 7, "%d of 7 days have hours (write 'closed' for a closed day)" % len(days)
        if key == "description":
            n = len(str(v or "").strip())
            return 250 <= n <= 750, "%d characters" % n
        if key == "additional_categories":
            n = len(v or [])
            return n >= 1, "%d extra categories" % n
        if key == "services":
            n = len(v or [])
            return n >= 3, "%d services" % n
        if key == "attributes":
            n = len(v or [])
            return n >= 1, "%d attributes" % n
        if key == "photos":
            n = int(v or 0)
            return n >= 10, "%d photos" % n
        if key == "reviews_reply":
            rate = profile.get("review_reply_rate")
            return rate is not None and float(rate) >= 0.8, "reply rate %s" % ("unknown" if rate is None else "%.0f%%" % (float(rate) * 100))
        return bool(str(v or "").strip()), ""

    earned = 0
    missing: list[str] = []
    thin: list[dict] = []
    for key, label, weight in CHECKLIST:
        ok, note = present(key)
        raw = profile.get(key)
        empty = raw in (None, "", [], {}, 0) and key not in ("address", "hours", "reviews_reply")
        if key == "address":
            empty = not _address_text(profile.get("address")).strip()
        if key == "hours":
            empty = not (profile.get("hours") or {})
        if key == "reviews_reply":
            empty = profile.get("review_reply_rate") is None
        if ok:
            earned += weight
        elif empty:
            missing.append(label)
        else:
            thin.append({"field": label, "note": note})
            earned += weight // 2
    return {"score": earned, "out_of": 100, "missing": missing, "thin": thin}


# ------------------------------------------------------------------------------------------------------- NAP consistency

def compare_nap(reference: Nap, other: Nap) -> dict:
    """Per field: 'same' (identical text), 'format' (same after normalising) or 'mismatch'. A field the other source does not give is 'absent'."""
    def one(a: str, b: str, norm) -> str:
        if not b.strip():
            return "absent"
        if a.strip() == b.strip():
            return "same"
        return "format" if norm(a) == norm(b) else "mismatch"

    return {"source": other.source, "name": one(reference.name, other.name, normalize_name), "address": one(reference.address, other.address, normalize_address),
            "phone": one(reference.phone, other.phone, normalize_phone), "values": {"name": other.name, "address": other.address, "phone": other.phone}}


def nap_report(reference: Nap, others: Sequence[Nap]) -> dict:
    rows = [compare_nap(reference, o) for o in others]
    return {"reference": {"name": reference.name, "address": reference.address, "phone": reference.phone, "source": reference.source}, "rows": rows,
            "mismatches": [(r["source"], f) for r in rows for f in ("name", "address", "phone") if r[f] == "mismatch"],
            "format_only": [(r["source"], f) for r in rows for f in ("name", "address", "phone") if r[f] == "format"],
            "absent": [(r["source"], f) for r in rows for f in ("name", "address", "phone") if r[f] == "absent"]}


# ------------------------------------------------------------------------------------------------------- review velocity

def parse_reviews(csv_text: str) -> list[tuple[date, float | None]]:
    """Rows of `date[,rating]` with a header row; dates as yyyy-mm-dd or with slashes, month first unless the file shows it puts the day first. A row with no
    readable date is left out here and counted by `unread_reviews`."""
    rows = _rows(csv_text)
    raws = [(r.get("date") or r.get("created") or "").split(" ")[0].split("T")[0] for r in rows]
    day_first = any(m and int(m.group(1)) > 12 for m in (re.match(r"(\d{1,2})/\d{1,2}/\d{4}$", raw) for raw in raws))
    out: list[tuple[date, float | None]] = []
    for r, raw in zip(rows, raws):
        for pattern in ("%Y-%m-%d", "%d/%m/%Y" if day_first else "%m/%d/%Y"):
            try:
                d = datetime.strptime(raw, pattern).date()
                break
            except ValueError:
                continue
        else:
            continue
        rating = r.get("rating") or r.get("stars") or ""
        out.append((d, float(rating) if rating else None))
    return out


def unread_reviews(csv_text: str) -> int:
    """How many rows `parse_reviews` could not date."""
    return len(_rows(csv_text)) - len(parse_reviews(csv_text))


def _count(reviews: Sequence[tuple[date, float | None]], start: date, end: date) -> int:
    """Reviews dated from `start` up to and including `end`."""
    return sum(1 for d, _r in reviews if start <= d <= end)


def review_velocity(reviews: Sequence[tuple[date, float | None]], as_of: date) -> dict:
    dated = [(d, r) for d, r in reviews if d <= as_of]
    last_30 = _count(dated, as_of - timedelta(days=29), as_of)
    last_90 = _count(dated, as_of - timedelta(days=89), as_of)
    prev_90 = _count(dated, as_of - timedelta(days=179), as_of - timedelta(days=90))
    last_365 = _count(dated, as_of - timedelta(days=364), as_of)
    months: list[tuple[str, int]] = []
    y, m = as_of.year, as_of.month
    for _ in range(12):
        months.append(("%04d-%02d" % (y, m), sum(1 for d, _r in dated if d.year == y and d.month == m)))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    recent = [r for d, r in dated if d >= as_of - timedelta(days=89) and r is not None]
    last = max((d for d, _r in dated), default=None)
    since = (as_of - last).days if last else None
    flags = []
    if last is None:
        flags.append("no reviews on file")
    else:
        if since is not None and since > 60:
            flags.append("no review for %d days" % since)
        if prev_90 and last_90 < prev_90 * 0.6:
            flags.append("the last 90 days brought %d reviews against %d in the 90 before" % (last_90, prev_90))
        if last_30 == 0 and last is not None:
            flags.append("no review in the last 30 days")
    return {"as_of": as_of.isoformat(), "total": len(dated), "last_30": last_30, "last_90": last_90, "previous_90": prev_90, "last_365": last_365,
            "per_month_last_90": round(last_90 / 3, 1), "days_since_last": since, "months": months,
            "average_stars_last_90": round(sum(recent) / len(recent), 2) if recent else None,
            "low_ratings_last_90": sum(1 for r in recent if r <= 2), "flags": flags}


def velocity_gap(ours: dict, theirs: dict) -> dict:
    """How the business's pace compares with a competitor's over the last 90 days."""
    mine, other = ours["last_90"], theirs["last_90"]
    return {"ours_last_90": mine, "theirs_last_90": other, "difference": mine - other, "ratio": round(mine / other, 2) if other else None,
            "behind": mine < other}


# ------------------------------------------------------------------------------------------------------- the whole audit

def audit(profile: dict, page_html: str | None, citations_csv: str | None, reviews_csv: str | None, as_of: date, competitor_reviews_csv: str | None = None) -> dict:
    reference = nap_from_profile(profile)
    others: list[Nap] = []
    if page_html is not None:
        others.append(nap_from_page(scan(page_html)))
    if citations_csv is not None:
        others.extend(nap_from_citations(citations_csv))
    out: dict[str, Any] = {"business": profile.get("name", ""), "as_of": as_of.isoformat(), "gbp": gbp_completeness(profile), "nap": nap_report(reference, others)}
    if reviews_csv is not None:
        out["reviews"] = review_velocity(parse_reviews(reviews_csv), as_of)
        out["reviews"]["unread"] = unread_reviews(reviews_csv)
        if competitor_reviews_csv is not None:
            out["reviews"]["against_competitor"] = velocity_gap(out["reviews"], review_velocity(parse_reviews(competitor_reviews_csv), as_of))
    out["fix_first"] = fix_first(out)
    return out


def fix_first(result: dict) -> list[str]:
    """The prescribe step: what to fix first, in the order that moves a local listing most. NAP mismatches first (they split a business's signals), then review pace, then missing profile fields."""
    items: list[str] = []
    for source, field_name in result["nap"]["mismatches"]:
        items.append("%s: %s differs from the profile (%s)" % (source, field_name, next(r["values"][field_name] for r in result["nap"]["rows"] if r["source"] == source)))
    rev = result.get("reviews")
    if rev:
        items.extend(rev["flags"])
        gap = rev.get("against_competitor")
        if gap and gap["behind"]:
            items.append("the competitor got %d reviews in the last 90 days against %d" % (gap["theirs_last_90"], gap["ours_last_90"]))
    items.extend("profile: %s is missing" % m for m in result["gbp"]["missing"])
    items.extend("profile: %s is thin (%s)" % (t["field"], t["note"]) for t in result["gbp"]["thin"])
    items.extend("%s: %s is written differently (%s)" % (s, f, next(r["values"][f] for r in result["nap"]["rows"] if r["source"] == s)) for s, f in result["nap"]["format_only"])
    return items


def render(result: dict) -> str:
    g, n = result["gbp"], result["nap"]
    lines = ["Local SEO audit: %s (as of %s)" % (result["business"], result["as_of"]), "",
             "GBP completeness: %d of %d" % (g["score"], g["out_of"])]
    lines += ["  missing: " + (", ".join(g["missing"]) or "nothing")]
    lines += ["  thin: " + ("; ".join("%s (%s)" % (t["field"], t["note"]) for t in g["thin"]) or "nothing")]
    lines += ["", "NAP consistency against the profile"]
    for r in n["rows"]:
        lines.append("  %-24s name %-8s address %-8s phone %s" % (r["source"], r["name"], r["address"], r["phone"]))
    rev = result.get("reviews")
    if rev:
        lines += ["", "Review velocity: %d in 30 days, %d in 90 (%d in the 90 before), %d in a year; last review %s days ago" % (
            rev["last_30"], rev["last_90"], rev["previous_90"], rev["last_365"], rev["days_since_last"])]
        lines += ["  stars last 90 days: %s, low ratings: %d" % (rev["average_stars_last_90"], rev["low_ratings_last_90"])]
        if rev.get("unread"):
            lines += ["  rows left out because their date could not be read: %d" % rev["unread"]]
    lines += ["", "Fix first"] + ["  %d. %s" % (i + 1, t) for i, t in enumerate(result["fix_first"])]
    return "\n".join(lines)
