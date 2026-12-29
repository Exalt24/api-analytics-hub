from decimal import Decimal
from pathlib import Path

import pytest

from app.research.shortlist import Terms, assess, render, shortlist

ROOT = Path(__file__).resolve().parents[1]
HEADER = "product,supplier,supplier_price,shipping,sell_price,competitor_low,demand_note\n"


def row(**over):
    base = {"product": "Belt", "supplier": "A", "supplier_price": "30", "shipping": "3", "sell_price": "110",
            "competitor_low": "100", "demand_note": "winter"}
    return {**base, **over}


def test_margin_takes_out_gst_card_fee_and_cost_net_of_gst():
    r = assess(row(), 2)
    # 110 - 10 GST - (110 x 1.75% + 0.30 = 2.225) - (33 - 3 GST = 30) = 67.775
    assert r.margin == Decimal("67.78")
    assert r.landed_cost == Decimal("33.00")
    assert round(r.margin_share, 4) == Decimal("0.6778")
    assert r.keep


def test_a_store_not_registered_for_gst_neither_pays_nor_claims_it():
    r = assess(row(), 2, Terms(gst_registered=False))
    assert r.margin == Decimal("74.78")  # 110 - 2.225 - 33


@pytest.mark.parametrize("over,problem", [
    ({"supplier_price": "120"}, "loses money before any advertising"),
    ({"supplier_price": "90"}, "margin under 30%"),
    ({"competitor_low": ""}, "no competitor price checked"),
    ({"competitor_low": "95"}, "priced more than 15% above the cheapest competitor"),
    ({"demand_note": " "}, "no demand evidence written down"),
])
def test_each_reason_keeps_a_product_off_the_list(over, problem):
    r = assess(row(**over), 2)
    assert problem in r.problems and not r.keep


def test_exactly_fifteen_percent_above_is_still_accepted():
    assert assess(row(sell_price="115", competitor_low="100"), 2).keep


@pytest.mark.parametrize("over,word", [
    ({"supplier_price": "cheap"}, "not an amount"),
    ({"shipping": "-1"}, "zero or more"),
    ({"shipping": "NaN"}, "zero or more"),
    ({"sell_price": "0"}, "above zero"),
    ({"product": ""}, "product is empty"),
])
def test_a_bad_row_names_its_number(over, word):
    with pytest.raises(ValueError, match=rf"row 7: .*{word}"):
        assess(row(**over), 7)


def test_a_missing_column_is_named():
    with pytest.raises(ValueError, match="no column: shipping"):
        shortlist("product,supplier,supplier_price,sell_price\nx,y,1,2\n")


def test_kept_products_come_first_by_margin_and_the_rest_say_why():
    text = HEADER + "small,A,10,0,40,38,ok\nlosing,A,90,0,50,48,ok\nbig,A,30,0,110,100,ok\n"
    results = shortlist("\ufeff" + text)
    assert [r.product for r in results] == ["big", "small", "losing"]
    page = render(results)
    assert "2 of 3 candidates" in page
    assert "- losing (A), margin $-" in page and "loses money" in page


def test_the_sample_sheet_runs():
    results = shortlist((ROOT / "docs" / "sample-candidates.csv").read_text(encoding="utf-8"))
    assert len(results) == 5 and 0 < sum(r.keep for r in results) < 5
