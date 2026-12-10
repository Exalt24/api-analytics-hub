"""A landing page teardown: what a public page asks a visitor to do, how it asks, and what it tracks.

WHAT IT REPORTS from one page's HTML.
  Headline     the H1 (the title when there is none), and the ad copy style it uses: a question, a number, a how-to, a benefit word, urgency, a price or discount, a place name.
  Calls to act the buttons and links whose words ask for something (call, get, book, request, start, download, free quote), the `tel:` and `mailto:` links, and where each one goes.
  Forms        every form's action and method, each field with its label, type and whether it is required, the hidden fields (a source or click id field shows how a lead is attributed), the submit
               button words, and a friction rating from the count of required fields. A form posted to a third party (HubSpot, Formspree, Google Forms, Typeform, Jotform) is named.
  Capture steps  whether the page captures a lead in one step (a form), in several (fieldsets or step markers inside a form), by phone, by email, by a booking widget (Calendly and the like) or by a chat widget.
  Tracking     the tag and pixel names found in the page source, with the id where the source shows one: GA4, Google Tag Manager, Google Ads, Meta, TikTok, LinkedIn, Bing, Hotjar, Clarity, HubSpot, call
               tracking (CallRail).

WHAT IT CANNOT SEE. It reads the HTML the server sends and does not run JavaScript, so a form, a pixel or a pop-up that a script adds after the page loads is not in the report; the report says
so. `fetch` loads one public page, politely: it reads robots.txt first and refuses a page the file disallows, sends a plain user agent, and takes one page, no crawling.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from typing import Any

from app.seo.html_scan import Form, Page, scan

USER_AGENT = "page-teardown/1.0 (single public page read for an audit)"
MAX_BYTES = 2_000_000

CTA_WORDS = re.compile(r"\b(call|get|book|schedule|request|start|claim|download|free (?:quote|estimate|consult\w*|audit)|contact|sign up|subscribe|order|buy|try|reserve|apply|"
                       r"talk to|speak|text|chat|see pricing|learn more|find out|check)\b", re.I)
URGENCY = re.compile(r"\b(now|today|limited|last chance|only \d+|hurry|ends|before|this week|same.day|24/7|emergency|urgent|spots? left)\b", re.I)
BENEFIT = re.compile(r"\b(free|save|more|faster|best|fix|stop|never|guarantee\w*|proven|easy|trusted|licensed|affordable|lowest|top)\b", re.I)
HOWTO = re.compile(r"^(how to|how|why|what|the \w+ guide|\d+ ways)\b", re.I)
PRICE = re.compile(r"(\$\s?\d|\d+\s?%\s?off|\bfrom \$|\bdiscount\b|\bfree (?:quote|estimate|inspection)\b)", re.I)
NUMBER = re.compile(r"\b\d+\b|\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b", re.I)
LOCAL = re.compile(r"\b(?:in|near|serving|around)\s+[A-Z][a-z]+", re.U)

THIRD_PARTY_FORMS = {"hubspot": "HubSpot", "formspree": "Formspree", "docs.google.com/forms": "Google Forms", "typeform": "Typeform", "jotform": "Jotform", "wufoo": "Wufoo",
                     "mailchimp": "Mailchimp", "list-manage": "Mailchimp", "formstack": "Formstack", "netlify": "Netlify Forms", "zapier": "Zapier", "airtable": "Airtable"}
BOOKING = {"calendly": "Calendly", "acuityscheduling": "Acuity", "squareup.com/appointments": "Square Appointments", "cal.com": "Cal.com", "savvycal": "SavvyCal", "tidycal": "TidyCal"}
CHAT = {"intercom": "Intercom", "drift": "Drift", "tawk.to": "Tawk.to", "livechatinc": "LiveChat", "crisp.chat": "Crisp", "tidio": "Tidio", "usemessages.com": "HubSpot chat", "zendesk": "Zendesk chat",
        "olark": "Olark", "podium": "Podium"}

# name, pattern over the page source, the id pattern in group 1 when there is one
TRACKERS = (
    ("Google Analytics 4", r"googletagmanager\.com/gtag/js\?id=(G-[A-Z0-9]+)|gtag\(\s*['\"]config['\"]\s*,\s*['\"](G-[A-Z0-9]+)"),
    ("Universal Analytics", r"\b(UA-\d{4,}-\d+)"),
    ("Google Tag Manager", r"\b(GTM-[A-Z0-9]{4,})"),
    ("Google Ads", r"\b(AW-\d{6,})"),
    ("Meta pixel", r"connect\.facebook\.net/[^'\"]*fbevents\.js|fbq\(\s*['\"]init['\"]\s*,\s*['\"](\d+)|facebook\.com/tr\?id=(\d+)"),
    ("TikTok pixel", r"analytics\.tiktok\.com|ttq\.load\(\s*['\"]([A-Z0-9]+)"),
    ("LinkedIn Insight", r"snap\.licdn\.com|_linkedin_partner_id\s*=\s*['\"](\d+)"),
    ("Microsoft Ads (UET)", r"bat\.bing\.com/bat\.js|bat\.bing\.com/action"),
    ("Hotjar", r"static\.hotjar\.com|hjid\s*:\s*(\d+)"),
    ("Microsoft Clarity", r"clarity\.ms/tag/([a-z0-9]+)"),
    ("HubSpot", r"js\.hs-scripts\.com/(\d+)\.js|js\.hsforms\.net"),
    ("CallRail", r"cdn\.callrail\.com|calltrk\.com"),
    ("Pinterest tag", r"s\.pinimg\.com/ct/core\.js|pintrk\("),
)
ATTRIBUTION_FIELDS = re.compile(r"(utm_|gclid|fbclid|msclkid|ttclid|source|campaign|referr|click_?id|gad_)", re.I)


class FetchRefused(Exception):
    """The page was not read: robots.txt disallows it, the answer was not HTML, or the load failed."""


def fetch(url: str, *, timeout: float = 15.0) -> str:
    """Load ONE public page: robots.txt first (a disallowed path is refused), a plain user agent, a size cap, no crawling."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchRefused("only http and https pages are read")
    robots = urllib.robotparser.RobotFileParser()
    robots.set_url("%s://%s/robots.txt" % (parts.scheme, parts.netloc))
    try:
        req = urllib.request.Request(robots.url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            robots.parse(resp.read(200_000).decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise FetchRefused("robots.txt refuses access (%d)" % e.code) from None
        robots.parse([])                            # no robots.txt (404 and the like) means everything is allowed
    except OSError as e:
        raise FetchRefused("robots.txt could not be read: %s" % e) from None
    if not robots.can_fetch(USER_AGENT, url):
        raise FetchRefused("robots.txt disallows this page for %s" % USER_AGENT)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if "html" not in resp.headers.get("Content-Type", "").lower():
                raise FetchRefused("the answer is not HTML")
            raw = resp.read(MAX_BYTES + 1)
    except urllib.error.URLError as e:
        raise FetchRefused("the page did not load: %s" % e) from None
    if len(raw) > MAX_BYTES:
        raise FetchRefused("the page is over %d bytes" % MAX_BYTES)
    return raw.decode("utf-8", "replace")


# ------------------------------------------------------------------------------------------------------- the parts

def headline_style(text: str) -> list[str]:
    """The ad copy moves a headline makes, in a fixed order. An empty headline has none."""
    tags: list[str] = []
    if not text.strip():
        return tags
    if "?" in text:
        tags.append("question")
    if HOWTO.search(text.strip()):
        tags.append("how-to")
    if NUMBER.search(text):
        tags.append("number")
    if BENEFIT.search(text):
        tags.append("benefit")
    if URGENCY.search(text):
        tags.append("urgency")
    if PRICE.search(text):
        tags.append("price or offer")
    if LOCAL.search(text):
        tags.append("place name")
    return tags


def calls_to_action(page: Page) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for link in page.links:
        href = link.href.strip()
        low = href.lower()
        if low.startswith("tel:"):
            kind = "call"
        elif low.startswith("sms:"):
            kind = "text"
        elif low.startswith("mailto:"):
            kind = "email"
        elif CTA_WORDS.search(link.text):
            kind = "link"
        elif re.search(r"\b(btn|button|cta)\b", link.css, re.I) and link.text:
            kind = "link"
        else:
            continue
        key = (link.text, href)
        if key not in seen:
            seen.add(key)
            out.append({"text": link.text or href, "kind": kind, "goes_to": href})
    for b in page.buttons:
        if b.text and CTA_WORDS.search(b.text) and (b.text, "button") not in seen:
            seen.add((b.text, "button"))
            out.append({"text": b.text, "kind": "button", "goes_to": "form submit" if b.href.lower() == "submit" else "script"})
    return out


def _friction(required: int, total: int) -> str:
    visible = max(total, 0)
    if required <= 3 and visible <= 4:
        return "low"
    return "medium" if required <= 6 else "high"


def form_report(form: Form) -> dict:
    hidden = [f for f in form.fields if f.type == "hidden"]
    shown = [f for f in form.fields if f.type != "hidden"]
    required = [f for f in shown if f.required]
    low = form.action.lower()
    handler = next((name for key, name in THIRD_PARTY_FORMS.items() if key in low), None)
    steps = 1 + max(form.fieldsets - 1, 0) if form.fieldsets > 1 else 1 + (form.step_markers - 1 if form.step_markers > 1 else 0)
    return {"id": form.id or None, "action": form.action or "(same page)", "method": form.method, "third_party": handler,
            "fields": [{"name": f.name, "label": f.label or f.placeholder or f.name, "type": f.type, "required": f.required} for f in shown],
            "hidden": [{"name": f.name, "attribution": bool(ATTRIBUTION_FIELDS.search(f.name))} for f in hidden],
            "required_count": len(required), "field_count": len(shown), "steps": steps, "friction": _friction(len(required), len(shown)),
            "asks_for": sorted({kind for f in shown for kind, hit in (("phone", f.type == "tel" or "phone" in f.name.lower()), ("email", f.type == "email" or "email" in f.name.lower()),
                                                                          ("message", f.type == "textarea"), ("name", "name" in f.name.lower()), ("address", "address" in f.name.lower() or "zip" in f.name.lower())) if hit}),
            "submit_texts": sorted(set(form.submit_texts))}


def trackers(page: Page, extra_source: str = "") -> list[dict]:
    source = "\n".join(page.script_srcs + page.inline_scripts + page.iframes + page.image_srcs) + "\n" + extra_source
    found = []
    for name, pattern in TRACKERS:
        ids: list[str] = []
        hit = False
        for m in re.finditer(pattern, source):
            hit = True
            ids.extend(g for g in m.groups() if g)
        if hit:
            found.append({"tool": name, "ids": sorted(set(ids))})
    return found


def capture_steps(page: Page) -> dict:
    srcs = " ".join(page.script_srcs + page.iframes).lower()
    booking = sorted({name for key, name in BOOKING.items() if key in srcs or any(key in l.href.lower() for l in page.links)})
    chat = sorted({name for key, name in CHAT.items() if key in srcs})
    return {"form": bool(page.forms), "form_steps": max((form_report(f)["steps"] for f in page.forms), default=0), "phone": bool(page.tel_links), "email": bool(page.mailto_links),
            "booking_widget": booking, "chat_widget": chat}


def teardown(html: str, url: str = "") -> dict:
    page = scan(html)
    headline = page.h1[0] if page.h1 else page.title
    return {"url": url, "title": page.title, "meta_description": page.meta_description, "headline": headline, "headline_style": headline_style(headline),
            "subheads": page.h2[:6], "calls_to_action": calls_to_action(page), "forms": [form_report(f) for f in page.forms], "capture": capture_steps(page),
            "tracking": trackers(page), "limits": "read from the HTML the server sent; a form, pixel or widget added by JavaScript after load is not shown"}


def prescribe(result: dict) -> list[str]:
    """What a competitor's page tells us, as plain notes: where its funnel is thin and where it is strong."""
    notes: list[str] = []
    cap = result["capture"]
    if not result["calls_to_action"]:
        notes.append("no call to act in the HTML: the page does not ask for anything")
    for f in result["forms"]:
        if f["friction"] == "high":
            notes.append("form %s asks for %d required fields (high friction)" % (f["id"] or "unnamed", f["required_count"]))
        if f["hidden"] and not any(h["attribution"] for h in f["hidden"]):
            notes.append("form %s has hidden fields but none carries a source or click id" % (f["id"] or "unnamed"))
        if not f["hidden"]:
            notes.append("form %s carries no source or click id field: the lead cannot be tied to an ad" % (f["id"] or "unnamed"))
        if f["third_party"]:
            notes.append("form %s posts to %s" % (f["id"] or "unnamed", f["third_party"]))
    if cap["phone"] and not any(t["tool"] in ("CallRail",) for t in result["tracking"]):
        notes.append("a phone number is on the page with no call tracking script: calls cannot be tied to the page")
    if not result["tracking"]:
        notes.append("no analytics or ad tag found in the HTML")
    elif not any(t["tool"] in ("Google Ads", "Meta pixel", "TikTok pixel", "LinkedIn Insight", "Microsoft Ads (UET)") for t in result["tracking"]):
        notes.append("analytics only: no ad platform tag, so the page is not retargeting")
    if not cap["form"] and not cap["booking_widget"]:
        notes.append("the only ways to convert are %s" % (" and ".join(k for k in ("phone", "email") if cap[k]) or "none"))
    return notes


def render(result: dict) -> str:
    lines = ["Page teardown: %s" % (result["url"] or result["title"]), "Headline: %s  [%s]" % (result["headline"], ", ".join(result["headline_style"]) or "plain")]
    lines.append("Calls to act:")
    lines += ["  - %-10s %s -> %s" % (c["kind"], c["text"], c["goes_to"]) for c in result["calls_to_action"]] or ["  none"]
    for f in result["forms"]:
        lines.append("Form %s (%s %s, %d step%s, friction %s): %s" % (f["id"] or "unnamed", f["method"].upper(), f["action"], f["steps"], "" if f["steps"] == 1 else "s", f["friction"],
                                                                  ", ".join("%s%s" % (x["label"], "*" if x["required"] else "") for x in f["fields"])))
        if f["hidden"]:
            lines.append("  hidden: " + ", ".join(h["name"] for h in f["hidden"]))
    lines.append("Tracking: " + (", ".join("%s%s" % (t["tool"], " (%s)" % ", ".join(t["ids"]) if t["ids"] else "") for t in result["tracking"]) or "none found"))
    lines.append("Capture: " + ", ".join("%s" % k for k, v in result["capture"].items() if v and k not in ("form_steps",)))
    lines += ["Notes:"] + ["  - %s" % n for n in prescribe(result)]
    lines.append("(%s)" % result["limits"])
    return "\n".join(lines)
