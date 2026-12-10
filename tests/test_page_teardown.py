"""The landing page teardown (app/seo/teardown.py) against a stand-in page written for the test (tests/fixtures/seo/landing_page.html), and `fetch` against a local server.

No third party is contacted: the page is a fixture, and the polite-fetch tests run a tiny HTTP server on 127.0.0.1 that serves a page, a robots.txt that disallows one path, and a non-HTML answer.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.seo import teardown as td  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "seo"
PAGE = (FIX / "landing_page.html").read_text(encoding="utf-8")
R = td.teardown(PAGE, "fixture")


def test_headline_and_its_ad_copy_style():
    assert R["headline"] == "Is your roof leaking? Get a free estimate in Vancouver today"
    assert R["headline_style"] == ["question", "benefit", "urgency", "price or offer", "place name"]
    assert td.headline_style("") == []
    assert td.headline_style("Our company") == []


@pytest.mark.parametrize("text,tag", (("How to stop a leak", "how-to"), ("3 signs your roof is failing", "number"), ("Last chance: save big", "urgency"), ("From $99 a month", "price or offer"),
                                     ("Roofers serving Burnaby", "place name")))
def test_each_headline_move_is_detected_alone(text, tag):
    assert tag in td.headline_style(text)


def test_calls_to_action_name_kind_and_target():
    by_text = {c["text"]: c for c in R["calls_to_action"]}
    assert by_text["Get my free quote"]["kind"] == "link" and by_text["Get my free quote"]["goes_to"] == "#quote"
    assert by_text["Call (604) 555-0142"]["kind"] == "call"
    assert by_text["Email us"]["kind"] == "email"
    assert by_text["Book an inspection"]["goes_to"] == "https://calendly.com/ridgeline/inspection"
    assert "About" not in by_text
    assert by_text["Request my estimate"]["kind"] == "button"


def test_form_fields_labels_required_hidden_and_handler():
    (f,) = R["forms"]
    assert f["id"] == "quote" and f["method"] == "post" and f["third_party"] == "HubSpot"
    assert [(x["label"], x["type"], x["required"]) for x in f["fields"]] == [("Full name", "text", True), ("Phone", "tel", True), ("Email", "email", False),
                                                                          ("Street address", "text", True), ("What needs fixing?", "textarea", False)]
    assert f["hidden"] == [{"name": "utm_source", "attribution": True}, {"name": "gclid", "attribution": True}]
    assert f["required_count"] == 3 and f["field_count"] == 5 and f["friction"] == "medium" and f["steps"] == 1
    assert f["asks_for"] == ["address", "email", "message", "name", "phone"]
    assert f["submit_texts"] == ["Request my estimate"]


def test_tracking_tags_with_ids():
    found = {t["tool"]: t["ids"] for t in R["tracking"]}
    assert found["Google Analytics 4"] == ["G-TEST123456"]
    assert found["Google Ads"] == ["AW-1234567890"]
    assert found["Meta pixel"] == ["445566778899"]
    assert found["HubSpot"] == ["998877"]
    assert "CallRail" in found
    assert "TikTok pixel" not in found and "Hotjar" not in found


def test_capture_summary_and_notes():
    cap = R["capture"]
    assert cap["form"] and cap["phone"] and cap["email"] and cap["booking_widget"] == ["Calendly"] and cap["chat_widget"] == []
    notes = td.prescribe(R)
    assert "form quote posts to HubSpot" in notes
    assert not any("call tracking" in n for n in notes)          # CallRail is on the page


def test_a_thin_page_is_called_out():
    html = "<h1>Acme</h1><a href='tel:6045550100'>555</a><form><input name='a' required><input name='b' required><input name='c' required><input name='d' required><input name='e' required>" \
           "<input name='f' required><input name='g' required></form>"
    notes = td.prescribe(td.teardown(html))
    assert any("high friction" in n for n in notes)
    assert any("no source or click id" in n for n in notes)
    assert any("no call tracking script" in n for n in notes)
    assert any("no analytics or ad tag" in n for n in notes)


def test_multistep_form_counts_fieldsets():
    html = "<form><fieldset><input name='a'></fieldset><fieldset><input name='b'></fieldset><fieldset><input name='c'></fieldset></form>"
    assert td.teardown(html)["forms"][0]["steps"] == 3


def test_a_form_added_by_script_is_not_seen_and_the_report_says_so():
    result = td.teardown("<h1>x</h1><script>document.body.innerHTML = '<form><input name=a></form>'</script>")
    assert result["forms"] == [] and "JavaScript" in result["limits"]


# ------------------------------------------------------------------------------------------------------- the polite fetch

class Handler(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self):
        Handler.hits.append(self.path)
        if self.path == "/robots.txt":
            body, kind = b"User-agent: *\nDisallow: /private\n", "text/plain"
        elif self.path == "/data.json":
            body, kind = b"{}", "application/json"
        else:
            body, kind = PAGE.encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture()
def server():
    Handler.hits = []
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.server_port
    srv.shutdown()
    srv.server_close()


def test_fetch_reads_robots_first_then_exactly_one_page(server):
    html = td.fetch(server + "/offer")
    assert "Ridgeline Roofing" in html
    assert Handler.hits == ["/robots.txt", "/offer"]


def test_fetch_refuses_a_disallowed_path_without_loading_it(server):
    with pytest.raises(td.FetchRefused, match="disallows"):
        td.fetch(server + "/private/page")
    assert Handler.hits == ["/robots.txt"]


def test_fetch_refuses_non_html_and_other_schemes(server):
    with pytest.raises(td.FetchRefused, match="not HTML"):
        td.fetch(server + "/data.json")
    with pytest.raises(td.FetchRefused, match="http and https"):
        td.fetch("file:///etc/passwd")


def test_cli_file_and_url_modes_and_failure(server, tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import page_teardown as cli
    assert cli.main(["--file", str(FIX / "landing_page.html"), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["headline"].startswith("Is your roof leaking")
    assert cli.main(["--url", server + "/offer"]) == 0
    assert "Page teardown:" in capsys.readouterr().out
    assert cli.main(["--url", server + "/private/x"]) == 2
    assert cli.main(["--file", str(tmp_path / "missing.html")]) == 2
