"""The browser test stubs the dashboard data by hand. A field added to the response and not to the stub fails here, before a push, instead of in the browser job after it."""
import re
from pathlib import Path

from app.api.main import SALES_PLATFORMS, STORE_PLATFORMS, KpiPoint, KpiResponse

SPEC = Path(__file__).resolve().parents[1] / "web" / "cypress" / "e2e" / "states.cy.ts"


def test_the_stubbed_dashboard_data_has_every_field_the_api_declares():
    text = SPEC.read_text(encoding="utf-8")
    stub = re.search(r"^const kpis = \{\n(.*?)^\};", text, re.M | re.S).group(1)
    assert sorted(re.findall(r"^  (\w+):", stub, re.M)) == sorted(KpiResponse.model_fields)
    point = re.search(r"^const point = .*?=> \(\{(.*?)\}\);", text, re.M).group(1)
    assert sorted(part.split(":")[0].strip() for part in point.split(",")) == sorted(KpiPoint.model_fields)


def test_the_reports_count_the_same_platforms_as_stores_as_the_dashboard_does():
    text = (SPEC.parents[2] / "lib" / "report" / "data.ts").read_text(encoding="utf-8")
    listed = re.search(r"^export const STORE_PLATFORMS = \[(.*?)\];", text, re.M).group(1)
    assert tuple(re.findall(r'"(\w+)"', listed)) == tuple(STORE_PLATFORMS)


def test_the_dashboard_knows_the_same_platforms_as_sales_as_the_api_does():
    text = (SPEC.parents[2] / "lib" / "platforms.ts").read_text(encoding="utf-8")
    listed = re.search(r"^export const SALES_PLATFORMS = \[(.*?)\];", text, re.M).group(1)
    assert tuple(re.findall(r'"(\w+)"', listed)) == tuple(SALES_PLATFORMS)
