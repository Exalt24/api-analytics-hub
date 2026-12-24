from __future__ import annotations

import httpx
import pytest

from norway_leads.websites import Checker, candidate_hosts, proof_on_page

ORG = "999000001"
NAME = "EKSEMPEL TAK AS"


def test_guesses_come_from_the_email_domain_and_the_name():
    assert candidate_hosts("Blåbær & Sønn AS", "post@firma.invalid") == [
        ("firma.invalid", "email"), ("blabaersonn.no", "name"), ("blabaer-sonn.no", "name"),
        ("blaabaersoenn.no", "name"), ("blaabaer-soenn.no", "name")]
    assert candidate_hosts("EKSEMPEL TAK AS", "eier@gmail.com") == [("eksempeltak.no", "name"), ("eksempel-tak.no", "name")]


@pytest.mark.parametrize("text,proof", [
    ("Org.nr 999 000 001 MVA", "org number on page"), ("NO999000001MVA", "org number on page"),
    ("Velkommen til Eksempel  Tak AS", "company name on page"),
    ("Telefon 1999 000 001", ""), ("9990000012", ""), ("Eksempel Tak", ""), ("Eksempel Taktekking AS", ""), ("NyEksempel Tak AS", ""),
])
def test_only_the_org_number_or_the_exact_name_proves_it(text, proof):
    assert proof_on_page(text, ORG, NAME) == proof


def test_a_one_word_name_alone_proves_nothing():
    assert proof_on_page("Hansen holder til her", ORG, "HANSEN") == ""


def _checker(pages: dict, resolving=("eksempeltak.no",), **kwargs):
    asked: list[str] = []

    def handle(request):
        url = str(request.url)
        asked.append(url)
        answer = pages.get(url)
        if answer is None:
            return httpx.Response(404)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, html=answer)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    kwargs.setdefault("sleep", lambda _: None)
    return Checker(http, resolver=lambda host: host in resolving, **kwargs), asked


def test_a_page_with_the_org_number_is_verified():
    checker, _ = _checker({"https://eksempeltak.no/": "<footer>Org.nr. 999 000 001</footer>"})
    result = checker.check(ORG, NAME)
    assert (result.status, result.website, result.evidence, result.found_from) == (
        "verified", "https://eksempeltak.no/", "org number on page", "name")


def test_the_contact_page_is_read_when_the_front_page_shows_nothing():
    checker, asked = _checker({"https://eksempeltak.no/": '<a href="/kontakt">Kontakt</a><a href="https://annen.invalid/kontakt">x</a>',
                               "https://eksempeltak.no/kontakt": "<p>Eksempel Tak AS</p>"})
    assert checker.check(ORG, NAME).status == "verified"
    assert "https://annen.invalid/kontakt" not in asked


def test_a_site_that_shows_neither_is_unverified_and_no_domain_is_not_found():
    checker, _ = _checker({"https://eksempeltak.no/": "<p>Domain for sale</p>"})
    result = checker.check(ORG, NAME)
    assert (result.status, result.website) == ("unverified", "")
    checker, asked = _checker({}, resolving=())
    assert checker.check(ORG, NAME).status == "not found" and asked == []


def test_robots_txt_is_honoured():
    checker, asked = _checker({"https://eksempeltak.no/robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /"),
                               "https://eksempeltak.no/": "Org.nr 999000001"})
    result = checker.check(ORG, NAME)
    assert result.status == "unverified" and "robots.txt" in result.evidence
    assert asked == ["https://eksempeltak.no/robots.txt"]


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_refused_or_broken_robots_file_means_nothing_is_fetched(status):
    checker, asked = _checker({"https://eksempeltak.no/robots.txt": httpx.Response(status),
                               "https://eksempeltak.no/": "Org.nr 999000001"})
    assert checker.check(ORG, NAME).status == "unverified" and len(asked) == 1


def test_a_redirect_to_a_directory_is_not_the_business_site():
    checker, asked = _checker({"https://eksempeltak.no/": httpx.Response(301, headers={"location": "https://www.proff.no/x"}),
                               "https://www.proff.no/x": "Org.nr 999000001"})
    result = checker.check(ORG, NAME)
    assert result.status == "unverified" and "directory" in result.evidence and "https://www.proff.no/x" not in asked


def test_a_page_that_trickles_in_is_given_up():
    now = [0.0]

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(100):
                now[0] += 5.0
                yield b"Org.nr 999000001 "

    checker, _ = _checker({"https://eksempeltak.no/": httpx.Response(200, stream=Trickle())}, clock=lambda: now[0])
    assert checker.fetch("https://eksempeltak.no/") == ("", "", "could not load (ReadTimeout)")
    assert now[0] <= 30, "the read stopped soon after the limit"


def test_requests_are_kept_apart_by_the_delay():
    now = [0.0]
    pauses: list[float] = []

    def sleep(seconds):
        pauses.append(seconds)
        now[0] += seconds

    checker, asked = _checker({"https://eksempeltak.no/": "ingenting"}, delay=1.5, sleep=sleep, clock=lambda: now[0])
    checker.check(ORG, NAME)
    assert len(asked) > 1 and pauses == [1.5] * (len(asked) - 1)
