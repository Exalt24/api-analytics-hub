"""Review round 62: the file and page readers of the command-line tools survive what a spreadsheet or a competitor's page really holds."""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.affiliate import reconcile  # noqa: E402
from app.inventory import shipments  # noqa: E402
from app.price_watch import store  # noqa: E402
from app.price_watch.scraper import BrowserUnavailable, ScrapedProduct, extract_product  # noqa: E402
from app.research import shortlist  # noqa: E402
from app.seo import local_audit  # noqa: E402

BOM = "\ufeff"


def page(**offer) -> dict:
    return {"jsonld": [json.dumps({"@type": "Product", "name": "Lamp " * 100, "sku": "L1", "offers": {"price": "10.00", **offer}})]}


@pytest.mark.parametrize("availability", [{"@id": "https://schema.org/InStock"}, ["https://schema.org/InStock"], {"name": "InStock"}])
def test_availability_written_as_an_object_or_a_list_is_read(availability):
    assert extract_product(page(availability=availability, priceCurrency="AUD"), "u").availability == "in_stock"


@pytest.mark.parametrize("currency", ["Dollar", {"code": "AUD"}, 36])
def test_a_currency_that_is_no_code_is_not_kept(currency):
    got = extract_product(page(priceCurrency=currency), "u", assume_currency="AUD")
    assert (got.currency, got.price_minor, len(got.title)) == ("AUD", 1000, 300)
    assert any("assumed AUD" in p for p in got.problems)
    assert extract_product(page(priceCurrency=currency), "u").price_minor is None
    shipped = extract_product(page(priceCurrency="AUD", shippingDetails={"shippingRate": {"value": "5", "currency": currency}}), "u")
    assert shipped.shipping_minor == 500


class Listings:
    async def fetch(self, query, *args):
        if "competitor_listing" in query:
            return [{"id": "a", "competitor": "x", "url": "odd"}, {"id": "b", "competitor": "x", "url": "fine"}]
        return [{"currency": "AUD"}]


class Db:
    @asynccontextmanager
    async def tenant(self, tenant_id):
        yield Listings()


class Scraper:
    def __init__(self, fails_with):
        self.fails_with = fails_with

    async def scrape(self, url, *, assume_currency=None):
        if url == "odd":
            raise self.fails_with
        return ScrapedProduct(url, "Lamp", "L1", None, 1000, None, "AUD", "in_stock", None, None)


def test_one_page_that_cannot_be_read_does_not_stop_the_scan(monkeypatch):
    kept = []

    async def record(conn, tenant_id, listing_id, scraped, day):
        kept.append((listing_id, scraped.problems))
        return {"status": "unchanged", "reason": ""}

    monkeypatch.setattr(store, "record_scan", record)
    results = asyncio.run(store.scan_tenant(Db(), "t", Scraper(KeyError("odd")), date(2027, 1, 2)))
    assert [(r["url"], r["price_minor"]) for r in results] == [("odd", None), ("fine", 1000)]
    assert kept == [("a", ("this page could not be read (KeyError)",)), ("b", ())]


def test_a_browser_that_will_not_start_still_stops_the_scan():
    with pytest.raises(BrowserUnavailable):
        asyncio.run(store.scan_tenant(Db(), "t", Scraper(BrowserUnavailable("no Chromium")), date(2027, 1, 2)))


def test_a_marked_csv_and_slash_dates_are_read_by_the_audit():
    citations = BOM + "source,name,address,phone\nYelp,Acme,1 Main St,555-0100\n,,,\n"
    assert [n.source for n in local_audit.nap_from_citations(citations)] == ["Yelp"]
    reviews = BOM + "date,rating\n11/28/2026,5\n11/20/2026 14:05,4\n2026-11-01,3\nlast week,2\n,\n"
    assert [d for d, _ in local_audit.parse_reviews(reviews)] == [date(2026, 11, 28), date(2026, 11, 20), date(2026, 11, 1)]
    assert local_audit.unread_reviews(reviews) == 1
    said = local_audit.render(local_audit.audit({"name": "Acme"}, None, None, reviews, date(2026, 11, 30)))
    assert "3 in 30 days" in said and "rows left out because their date could not be read: 1" in said


def test_a_file_that_puts_the_day_first_is_read_that_way():
    assert [d for d, _ in local_audit.parse_reviews("date\n28/11/2026\n02/11/2026\n")] == [date(2026, 11, 28), date(2026, 11, 2)]


def test_rows_of_bare_commas_are_passed_over(tmp_path):
    head = "order_ref,tracking,carrier,status,shipped_on"
    assert len(shipments.parse_csv(head + "\nA1,T1,UPS,In transit,2027-01-01\n,,,,\n,,,,\n", date(2027, 1, 2))) == 1
    columns = list(shortlist.REQUIRED)
    assert shortlist.shortlist(",".join(columns) + "\n" + "," * (len(columns) - 1) + "\n") == []
    sales = tmp_path / "sales.csv"
    sales.write_text(",".join(reconcile.REQUIRED) + "\n" + "," * (len(reconcile.REQUIRED) - 1) + "\n", encoding="utf-8")
    assert reconcile.read_sales(sales) == []


def test_the_audit_reads_files_a_spreadsheet_or_notepad_marked(tmp_path, capsys):
    import local_seo_audit

    (tmp_path / "profile.json").write_text(json.dumps({"name": "Acme"}), encoding="utf-8-sig")
    (tmp_path / "reviews.csv").write_text("date,rating\n2026-11-28,5\n", encoding="utf-8-sig")
    assert local_seo_audit.main(["--profile", str(tmp_path / "profile.json"), "--reviews", str(tmp_path / "reviews.csv"), "--as-of", "2026-11-30"]) == 0
    assert "1 in 30 days" in capsys.readouterr().out
