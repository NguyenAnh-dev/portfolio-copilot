from decimal import Decimal

import pytest
from pydantic import ValidationError

from copilot.domain import Holding


@pytest.mark.parametrize(
    "raw, expected",
    [
        (" tsla ", "TSLA"),
        ("TSLA", "TSLA"),
        ("aapl", "AAPL"),
        ("\tspy\n", "SPY"),
        ("brk.b", "BRK.B"),
        ("brk-b", "BRK-B"),
        ("evco.demo", "EVCO.DEMO"),
        ("A", "A"),
        ("ABCDEFGHIJ", "ABCDEFGHIJ"),
    ],
)
def test_ticker_is_trimmed_and_uppercased(raw, expected):
    assert Holding(ticker=raw, shares=Decimal("1")).ticker == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "1ABC", ".ABC", "-ABC", "AB CD", "AB_CD", "ABCDEFGHIJK", "AB$", "ßß", "ÀBC"],
)
def test_invalid_tickers_are_rejected(raw):
    with pytest.raises(ValidationError):
        Holding(ticker=raw, shares=Decimal("1"))


@pytest.mark.parametrize("raw", [None, 123, ["TSLA"]])
def test_non_string_ticker_is_rejected(raw):
    with pytest.raises(ValidationError):
        Holding(ticker=raw, shares=Decimal("1"))


@pytest.mark.parametrize(
    "raw, expected",
    [
        (Decimal("10"), Decimal("10")),
        (5, Decimal("5")),
        ("2.5", Decimal("2.5")),
        (" 2.5 ", Decimal("2.5")),
        ("0.000001", Decimal("0.000001")),  # smallest allowed amount
        ("123.456789", Decimal("123.456789")),  # exactly 6 decimals
        ("1.5000000", Decimal("1.5")),  # 7th decimal is a zero, so the value has 1 decimal
    ],
)
def test_valid_shares_are_exact_decimals(raw, expected):
    shares = Holding(ticker="TSLA", shares=raw).shares
    assert isinstance(shares, Decimal)
    assert shares == expected


def test_fractional_shares_keep_exact_value():
    # A float 0.1 + 0.2 would be 0.30000000000000004; Decimal must stay exact.
    shares = Holding(ticker="TSLA", shares=Decimal("0.1") + Decimal("0.2")).shares
    assert shares == Decimal("0.3")


@pytest.mark.parametrize("raw", [0, "0", Decimal("0"), "0.000000"])
def test_zero_shares_are_rejected(raw):
    with pytest.raises(ValidationError, match="greater than 0"):
        Holding(ticker="TSLA", shares=raw)


@pytest.mark.parametrize("raw", [-1, "-0.5", Decimal("-0.000001")])
def test_negative_shares_are_rejected(raw):
    with pytest.raises(ValidationError, match="greater than 0"):
        Holding(ticker="TSLA", shares=raw)


@pytest.mark.parametrize("raw", ["0.0000001", Decimal("1.1234567"), "5.1234561", "1e-7"])
def test_seven_decimal_shares_are_rejected(raw):
    with pytest.raises(ValidationError, match="at most 6 decimal places"):
        Holding(ticker="TSLA", shares=raw)


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", Decimal("NaN")])
def test_non_finite_shares_are_rejected(raw):
    with pytest.raises(ValidationError, match="finite"):
        Holding(ticker="TSLA", shares=raw)


@pytest.mark.parametrize("raw", [1.5, 0.1, True, False])
def test_float_and_bool_shares_are_rejected(raw):
    with pytest.raises(ValidationError, match="not a float|Decimal, int, or numeric string"):
        Holding(ticker="TSLA", shares=raw)


@pytest.mark.parametrize("raw", ["abc", "", "1,000", None, [1]])
def test_unparseable_shares_are_rejected(raw):
    with pytest.raises(ValidationError):
        Holding(ticker="TSLA", shares=raw)


def test_holding_is_immutable_and_rejects_extra_fields():
    holding = Holding(ticker="TSLA", shares=Decimal("1"))
    with pytest.raises(ValidationError):
        holding.shares = Decimal("2")
    with pytest.raises(ValidationError):
        Holding(ticker="TSLA", shares=Decimal("1"), price=Decimal("100"))


def test_equal_holdings_compare_equal():
    assert Holding(ticker=" tsla ", shares="2") == Holding(ticker="TSLA", shares=Decimal("2"))
