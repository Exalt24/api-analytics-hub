"""The browser test stubs the dashboard data by hand. A field added to the response and not to the stub fails here, before a push, instead of in the browser job after it."""
import re
from pathlib import Path

from app.api.main import KpiPoint, KpiResponse

SPEC = Path(__file__).resolve().parents[1] / "web" / "cypress" / "e2e" / "states.cy.ts"


def test_the_stubbed_dashboard_data_has_every_field_the_api_declares():
    text = SPEC.read_text(encoding="utf-8")
    stub = re.search(r"^const kpis = \{\n(.*?)^\};", text, re.M | re.S).group(1)
    assert sorted(re.findall(r"^  (\w+):", stub, re.M)) == sorted(KpiResponse.model_fields)
    point = re.search(r"^const point = .*?=> \(\{(.*?)\}\);", text, re.M).group(1)
    assert sorted(part.split(":")[0].strip() for part in point.split(",")) == sorted(KpiPoint.model_fields)
