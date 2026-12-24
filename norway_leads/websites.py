"""Looks for the website of a business that has none in the register.

A site is accepted only when a page on it shows the org number or the exact registered company name. Anything else is `unverified` or
`not found`: neither says the business has no website. One request at a time with a pause between them, and robots.txt is honoured.
"""
from __future__ import annotations

import html
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from norway_leads import USER_AGENT
from norway_leads.normalize import LEGAL_SUFFIXES, name_key

#: Mail providers: their domain says nothing about the business's own site.
FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.no", "outlook.com", "outlook.no", "live.com", "live.no", "msn.com", "yahoo.com",
    "yahoo.no", "icloud.com", "me.com", "mac.com", "online.no", "frisurf.no", "broadpark.no", "getmail.no", "start.no", "lyse.net",
    "c2i.net", "altibox.no", "ntebb.no", "enivest.net", "bluezone.no", "tele2.no", "sensewave.com", "epost.no", "mail.com", "proton.me",
    "protonmail.com", "combitel.no", "haugnett.no", "loqal.no", "hotmail.se", "yahoo.co.uk",
})
#: Directories and social networks print org numbers for every business, so a page there is not the business's own site.
NOT_OWN_SITE = ("proff.no", "1881.no", "gulesider.no", "purehelp.no", "brreg.no", "facebook.com", "instagram.com", "linkedin.com",
                "finn.no", "mittanbud.no", "anbudstorget.no", "regnskapstall.no", "bizweb.no", "180.no")
CONTACT_WORDS = re.compile(r"kontakt|om-oss|om_oss|omoss|contact|about|personvern", re.I)
MAX_BYTES = 1_500_000
MAX_SECONDS = 20.0      # for one page: a server that trickles bytes passes every per read timeout
MAX_HOPS = 4
EXTRA_PAGES = 2


@dataclass(frozen=True)
class SiteResult:
    status: str             # "verified", "unverified" or "not found"
    website: str = ""
    evidence: str = ""      # why: "org number on page", "company name on page", or what stopped the check
    found_from: str = ""    # "name" or "email"


def candidate_hosts(name: str, email: str = "") -> list[tuple[str, str]]:
    """(host, where the guess came from). The email's own domain first, then .no domains built from the name."""
    hosts: list[tuple[str, str]] = []
    domain = email.rpartition("@")[2].lower()
    if re.fullmatch(r"[a-z0-9\-]+(\.[a-z0-9\-]+)+", domain) and domain not in FREE_MAIL:
        hosts.append((domain, "email"))
    words = name_key(name).split()
    for o_letter, a_ring in (("o", "a"), ("oe", "aa")):
        plain = [re.sub(r"[^a-z0-9]", "", word.replace("æ", "ae").replace("ø", o_letter).replace("å", a_ring)
                        .replace("é", "e").replace("ö", o_letter).replace("ä", "ae").replace("ü", "u")) for word in words]
        plain = [word for word in plain if word]
        for label in ("".join(plain), "-".join(plain)):
            if 3 <= len(label) <= 63 and all(label + ".no" != host for host, _ in hosts):
                hosts.append((label + ".no", "name"))
    return hosts


def page_text(markup: str) -> str:
    without_style = re.sub(r"(?is)<style\b.*?</style>", " ", markup)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", without_style)).split())


def proof_on_page(text: str, org_number: str, name: str) -> str:
    """What on the page shows it belongs to this business, or an empty string."""
    spaced = r"[\s.\-]?".join((org_number[:3], org_number[3:6], org_number[6:]))
    if re.search(rf"(?<!\d){spaced}(?!\d)", text):
        return "org number on page"
    words = name.split()
    # A one word name with no legal form ("HANSEN") is on too many pages to prove anything.
    if len(words) < 2 or (len(words) == 2 and words[0].casefold() in LEGAL_SUFFIXES and len(words[1]) < 3):
        return ""
    pattern = r"\s+".join(re.escape(word) for word in words)
    if re.search(rf"(?<!\w){pattern}(?!\w)", text, re.I):
        return "company name on page"
    return ""


def resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443)
    except (OSError, UnicodeError):
        return False
    return True


def _listed(host: str) -> bool:
    return any(host == other or host.endswith("." + other) for other in NOT_OWN_SITE)


class Checker:
    def __init__(self, http: httpx.Client, *, delay: float = 1.0, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, resolver: Callable[[str], bool] = resolves) -> None:
        self.http, self.delay, self.sleep, self.clock, self.resolver = http, delay, sleep, clock, resolver
        self._last: float | None = None
        self._robots: dict[str, RobotFileParser | None] = {}

    def _get(self, url: str) -> tuple[int, str, str]:
        """(status, location header, body), after the pause that keeps requests apart. Reads no more than MAX_BYTES."""
        if self._last is not None:
            wait = self._last + self.delay - self.clock()
            if wait > 0:
                self.sleep(wait)
        begun = self.clock()
        try:
            with self.http.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=10.0, follow_redirects=False) as response:
                body = bytearray()
                if response.status_code == 200:
                    for block in response.iter_bytes():
                        body.extend(block)
                        if len(body) >= MAX_BYTES:
                            break
                        if self.clock() - begun > MAX_SECONDS:
                            raise httpx.ReadTimeout("the page took too long")
                text = body.decode(response.charset_encoding or "utf-8", errors="replace") if body else ""
                return response.status_code, response.headers.get("location", ""), text
        finally:
            self._last = self.clock()

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            rules: RobotFileParser | None = RobotFileParser()
            try:
                target = origin + "/robots.txt"
                status, location, body = self._get(target)
                for _ in range(MAX_HOPS):
                    if not (300 <= status < 400 and location):
                        break
                    target = urljoin(target, location)
                    status, location, body = self._get(target)
                if status == 200:
                    rules.parse(body.splitlines())
                elif status in (401, 403) or status >= 500 or 300 <= status < 400:
                    rules = None            # refused or broken: fetch nothing
                else:
                    rules.parse([])         # no robots.txt: everything is allowed
            except (httpx.HTTPError, ValueError, LookupError):
                rules = None
            self._robots[origin] = rules
        rules = self._robots[origin]
        return rules is not None and rules.can_fetch(USER_AGENT, url)

    def fetch(self, url: str) -> tuple[str, str, str]:
        """(final url, markup, "") or ("", "", why not). Every redirect is checked against robots.txt again."""
        for _ in range(MAX_HOPS):
            if not self.allowed(url):
                return "", "", "robots.txt does not allow it"
            try:
                status, location, body = self._get(url)
            except (httpx.HTTPError, ValueError, LookupError) as error:
                return "", "", f"could not load ({type(error).__name__})"
            if 300 <= status < 400 and location:
                url = urljoin(url, location)
                if _listed(urlsplit(url).hostname or ""):
                    return "", "", "redirects to a directory or social network"
                continue
            if status != 200:
                return "", "", f"HTTP {status}"
            return url, body, ""
        return "", "", "too many redirects"

    def check_host(self, host: str, org_number: str, name: str) -> tuple[str, str, str]:
        """(url, proof, "") when a page proves it, else ("", "", why not)."""
        final, markup, why = self.fetch(f"https://{host}/")
        if why.startswith("could not load"):
            final, markup, why = self.fetch(f"http://{host}/")
        if why:
            return "", "", why
        proof = proof_on_page(page_text(markup), org_number, name)
        if proof:
            return final, proof, ""
        here = urlsplit(final).hostname
        links = dict.fromkeys(
            urljoin(final, link).partition("#")[0]
            for link in re.findall(r"""href\s*=\s*["']([^"'<>\s]+)["']""", markup) if CONTACT_WORDS.search(link)
        )
        for link in [link for link in links if urlsplit(link).hostname == here and urlsplit(link).scheme in ("http", "https")][:EXTRA_PAGES]:
            _, more, why = self.fetch(link)
            if not why and (proof := proof_on_page(page_text(more), org_number, name)):
                return final, proof, ""
        return "", "", "no org number or company name on the page"

    def check(self, org_number: str, name: str, email: str = "") -> SiteResult:
        tried: list[str] = []
        for host, found_from in candidate_hosts(name, email):
            if _listed(host):
                continue
            reachable = next((option for option in (host, "www." + host) if self.resolver(option)), "")
            if not reachable:
                continue
            url, proof, why = self.check_host(reachable, org_number, name)
            if proof:
                return SiteResult("verified", url, proof, found_from)
            tried.append(f"{host}: {why}")
        if tried:
            return SiteResult("unverified", "", "; ".join(tried))
        return SiteResult("not found", "", "no candidate domain resolves")
