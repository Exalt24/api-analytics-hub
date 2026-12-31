"""The Textract client and the receipt check against app/connectors/textract_fake.py.

Pinned: the call is signed with Signature Version 4 and the stand-in recomputes the signature (a wrong secret, a wrong region and a body changed after signing are refused); a throttle is retried
with a wait and a persistent one is handed back; a wrong access key is an AuthError; and `reconcile` finds the two errors a field service receipt shows: a total that is not items less discount
plus tax, and a separate savings line that repeats the discount already taken off (the figure 81.00 in place of 80.00 on a receipt of 80.00, 5.00 off, 6.00 tax, 86.00 total).
"""
from __future__ import annotations

import datetime as dt
import random
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.connectors.textract_fake import ACCESS_KEY, REGION, SECRET_KEY, FakeTextract, field  # noqa: E402
from app.orchestration.errors import ApiError, AuthError, RateLimitedError  # noqa: E402
from app.orchestration.textract import TextractClient, reconcile  # noqa: E402

IMG = b"\x89PNG-receipt-bytes"
NOW = lambda: dt.datetime(2026, 12, 19, 9, 30, 0, tzinfo=dt.timezone.utc)  # noqa: E731


def client(server: FakeTextract, **kw):
    slept: list[float] = []
    args = dict(access_key=ACCESS_KEY, secret_key=SECRET_KEY, region=REGION, endpoint=server.url, sleep=slept.append, now=NOW)
    args.update(kw)
    return TextractClient(**args), slept


GOOD = [field("SUBTOTAL", "80.00"), field("DISCOUNT", "5.00"), field("TAX", "6.00"), field("TOTAL", "81.00")]


def test_the_call_is_signed_and_the_stand_in_accepts_only_a_correct_signature():
    with FakeTextract() as server:
        server.load(IMG, GOOD)
        c, _ = client(server)
        doc = c.analyze_expense(IMG)
        seen = server.requests[0]
        assert seen.headers["x-amz-target"] == "Textract.AnalyzeExpense" and seen.headers["x-amz-date"] == "20261219T093000Z"
        assert seen.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=%s/20261219/us-east-1/textract/aws4_request" % ACCESS_KEY)
        assert TextractClient.summary(doc)["TOTAL"][0] == Decimal("81.00")
        bad, _ = client(server, secret_key="wrong-secret")
        with pytest.raises(ApiError) as err:
            bad.analyze_expense(IMG)
        assert "SignatureDoesNotMatch" in err.value.body or isinstance(err.value, AuthError)
        other, _ = client(server, region="eu-west-1")
        with pytest.raises(ApiError):
            other.analyze_expense(IMG)


def test_the_signature_covers_the_body_the_region_and_the_date():
    from app.orchestration.textract import sign_v4
    args = dict(method="POST", host="textract.us-east-1.amazonaws.com", path="/", headers={"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": "Textract.AnalyzeExpense"},
                body=b'{"a":1}', region="us-east-1", access_key=ACCESS_KEY, secret_key=SECRET_KEY, amz_date="20261219T093000Z")
    base = sign_v4(**args)["Authorization"]
    assert "SignedHeaders=content-type;host;x-amz-date;x-amz-target," in base
    for change in ({"body": b'{"a":2}'}, {"region": "eu-west-1"}, {"amz_date": "20261219T093001Z"}, {"secret_key": SECRET_KEY + "x"}):
        assert sign_v4(**{**args, **change})["Authorization"] != base
    assert sign_v4(**args)["Authorization"] == base


def test_a_wrong_access_key_is_an_auth_error_and_not_retried():
    with FakeTextract() as server:
        c, slept = client(server, access_key="AKIAWRONGWRONGWRONG")
        with pytest.raises(AuthError):
            c.analyze_expense(IMG)
        assert len(server.requests) == 1 and slept == []


def test_a_throttle_is_retried_with_a_wait_and_a_persistent_one_is_handed_back():
    with FakeTextract() as server:
        server.load(IMG, GOOD)
        server.throttle = 2
        c, slept = client(server)
        c.analyze_expense(IMG)
        assert len(server.requests) == 3 and len(slept) == 2
        server.throttle = 50
        with pytest.raises(RateLimitedError):
            c.analyze_expense(IMG)


def test_a_temporary_credential_sends_the_security_token_and_signs_it():
    with FakeTextract() as server:
        server.load(IMG, GOOD)
        c, _ = client(server, session_token="tok123")
        # the stand-in signs over x-amz-security-token too: a token it cannot verify would fail the signature
        c.analyze_expense(IMG)
        assert server.requests[0].headers["x-amz-security-token"] == "tok123" and "x-amz-security-token" in server.requests[0].headers["authorization"]


def test_an_empty_image_is_refused_before_any_call():
    with FakeTextract() as server:
        c, _ = client(server)
        with pytest.raises(ValueError):
            c.analyze_expense(b"")
        assert server.requests == []


def f(**kw):
    return {k: (Decimal(v), 99.0) for k, v in kw.items()}


def test_a_receipt_that_adds_up_has_no_problems():
    assert reconcile(f(SUBTOTAL="80.00", DISCOUNT="5.00", TAX="6.00", TOTAL="81.00")) == []
    assert reconcile(f(SUBTOTAL="80.00", TAX="6.00", TOTAL="86.00")) == []


def test_the_printed_receipt_80_less_5_plus_6_is_81_and_the_reader_total_of_86_is_not():
    """The reader that takes the savings line as one more deduction ends at a total that does not follow from the lines."""
    problems = reconcile(f(SUBTOTAL="80.00", DISCOUNT="5.00", TAX="6.00", TOTAL="86.00"))
    assert any("not the total 86.00" in p for p in problems)


def test_a_savings_line_that_repeats_the_discount_is_named_not_counted_twice():
    problems = reconcile(f(SUBTOTAL="80.00", DISCOUNT="5.00", SAVINGS="5.00", TAX="6.00", TOTAL="81.00"))
    assert problems == ["SAVINGS repeats the discount of 5.00: count it once"]
    assert reconcile(f(SUBTOTAL="80.00", DISCOUNT="5.00", SAVINGS="3.00", TAX="6.00", TOTAL="81.00")) == []


def test_low_confidence_and_missing_totals_are_problems():
    low = {"SUBTOTAL": (Decimal("80.00"), 99.0), "TOTAL": (Decimal("86.00"), 62.0)}
    assert any("TOTAL was read at 62 percent" in p for p in reconcile(low))
    assert reconcile({"TOTAL": (Decimal("1.00"), 99.0)}) == ["the reader found no SUBTOTAL"]


def test_a_decimal_comma_on_a_receipt_is_read_as_decimals_not_thousands():
    printed = ["42,50", "1.234,50", "1,234.50", "12,345", "4,2,5"]
    got = [TextractClient.summary({"ExpenseDocuments": [{"SummaryFields": [field("TOTAL", text)]}]}).get("TOTAL") for text in printed]
    assert [None if g is None else str(g[0]) for g in got] == ["42.50", "1234.50", "1234.50", "12345", None]


def test_summary_skips_a_field_that_is_not_a_number_and_keeps_the_first_of_a_repeated_type():
    doc = {"ExpenseDocuments": [{"SummaryFields": [field("TOTAL", "$1,086.50"), field("TOTAL", "9.99"), field("TAX", "n/a")]}]}
    assert TextractClient.summary(doc) == {"TOTAL": (Decimal("1086.50"), 99.0)}


@pytest.mark.parametrize("seed", range(60))
def test_random_receipts_reconcile_exactly_when_the_arithmetic_holds(seed):
    rnd = random.Random(seed)
    sub = Decimal(rnd.randint(1000, 500000)) / 100
    disc = Decimal(rnd.randint(0, 900)) / 100 if rnd.random() < 0.8 else Decimal(0)
    tax = (sub - disc) * Decimal("0.075")
    tax = tax.quantize(Decimal("0.01"))
    total = sub - disc + tax
    wrong = rnd.random() < 0.5
    shown = total + (Decimal("0.01") * rnd.randint(1, 500) if wrong else 0)
    fields = {"SUBTOTAL": (sub, 99.0), "TAX": (tax, 99.0), "TOTAL": (shown, 99.0)}
    if disc:
        fields["DISCOUNT"] = (disc, 99.0)
    dup = bool(disc) and rnd.random() < 0.5
    if dup:
        fields["SAVINGS"] = (disc, 99.0)
    problems = reconcile(fields)
    assert (not problems) == (not wrong and not dup)
    assert any("repeats the discount" in p for p in problems) == dup
    assert any("not the total" in p for p in problems) == wrong


def test_a_currency_printed_with_an_amount_does_not_stop_it_being_read():
    printed = ["\u20b11,120.00", "\u00a348.00", "15,00 \u20ac", "PHP 500.00", "500.00 PHP", "A$48.00", "US$1,086.50", "P500.00", "Rs. 20", "-\u00a35.00", "PCS 4", "ABC 12"]
    got = [TextractClient.summary({"ExpenseDocuments": [{"SummaryFields": [field("TOTAL", text)]}]}).get("TOTAL") for text in printed]
    assert [None if g is None else str(g[0]) for g in got] == ["1120.00", "48.00", "15.00", "500.00", "500.00", "48.00", "1086.50", "500.00", "20", "-5.00", None, None]


def test_the_minus_of_a_refund_stays_when_its_currency_is_written_in_letters():
    from app.orchestration.textract import _plain_number

    printed = ("-PHP 500.00", "-USD 42.50", "-RM 8.00", "-P500.00", "-$500.00", "PHP -500.00", "PHP 500.00", "500.00 PHP")
    assert [_plain_number(v) for v in printed] == ["-500.00", "-42.50", "-8.00", "-500.00", "-500.00", "-500.00", "500.00", "500.00"]
