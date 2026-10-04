from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from copilot.domain import Holding


def make(ticker="TSLA", shares="1"):
    return Holding(ticker=ticker, shares=shares)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" tsla ", "TSLA"),
        ("spy", "SPY"),
        ("brk.b", "BRK.B"),
        ("bf-b", "BF-B"),
        ("A", "A"),
        ("\tspy\n", "SPY"),
        ("evco.demo", "EVCO.DEMO"),
        ("ABCDEFGHIJ", "ABCDEFGHIJ"),
    ],
)
def test_ticker_is_normalized(raw, expected):
    assert make(ticker=raw).ticker == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "1ABC",
        "TS LA",
        "ABCDEFGHIJK",
        "TSLA$",
        ".SPY",
        "-ABC",
        "AB_CD",
        "ÀBC",
        None,
        5,
        ["TSLA"],
    ],
)
def test_invalid_ticker_rejected(raw):
    with pytest.raises(ValidationError):
        make(ticker=raw)


@pytest.mark.parametrize("raw", ["ß", "ßß", "ß.B", "ǆ"])
def test_non_ascii_ticker_rejected_before_uppercasing(raw):
    # "ß".upper() == "SS" would otherwise normalize to a valid-looking ticker.
    with pytest.raises(ValidationError, match="ASCII"):
        make(ticker=raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12", Decimal("12")),
        (" 0.25 ", Decimal("0.25")),
        ("0.000001", Decimal("0.000001")),
        ("1.123456", Decimal("1.123456")),
        (3, Decimal("3")),
        (Decimal("2.5"), Decimal("2.5")),
    ],
)
def test_valid_shares_accepted_exactly(raw, expected):
    shares = make(shares=raw).shares
    assert isinstance(shares, Decimal)
    assert shares == expected


def test_decimal_text_is_preserved():
    assert str(make(shares="1.500").shares) == "1.500"
    assert str(make(shares=Decimal("1.500")).shares) == "1.500"


def test_trailing_zeros_beyond_six_places_are_not_rounding():
    assert str(make(shares="1.5000000").shares) == "1.5000000"


@pytest.mark.parametrize(
    "raw",
    [
        0,
        "0",
        "0.000000",
        -1,
        "-0.5",
        "1.1234567",
        "0.0000001",
        Decimal("0.0000001"),
        0.5,
        1.0,
        True,
        "nan",
        "inf",
        "-inf",
        "1e2",
        "1_000",
        "abc",
        "",
        Decimal("NaN"),
        Decimal("Infinity"),
        None,
    ],
)
def test_invalid_shares_rejected(raw):
    with pytest.raises(ValidationError):
        make(shares=raw)


def test_precision_check_ignores_decimal_context():
    # 31 decimal places: a context-rounded normalize() would collapse this to 1.
    too_precise = "1." + "0" * 30 + "1"
    with pytest.raises(ValidationError):
        make(shares=too_precise)
    with pytest.raises(ValidationError):
        make(shares=Decimal(too_precise))


def test_precision_check_is_independent_of_active_context():
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = 3
        with pytest.raises(ValidationError):
            make(shares="1.0000001")
        assert make(shares="123456.123456").shares == Decimal("123456.123456")
        assert str(make(shares="1.50000000000").shares) == "1.50000000000"


def test_long_value_with_only_zero_excess_digits_is_accepted_unrounded():
    text = "1." + "0" * 5 + "5" + "0" * 40
    assert str(make(shares=text).shares) == text


def test_persistence_fields_default_to_none_before_saving():
    h = make()
    assert (h.id, h.portfolio_id, h.created_at, h.updated_at) == (None, None, None, None)


def test_full_planned_entity_fields_accepted():
    from datetime import UTC, datetime, timedelta, timezone

    stamp = datetime(2026, 10, 2, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    h = Holding(
        id=7, portfolio_id=1, ticker="spy", shares="2.5", created_at=stamp, updated_at=stamp
    )
    assert (h.id, h.portfolio_id, h.ticker) == (7, 1, "SPY")
    assert h.created_at == stamp
    assert h.created_at.utcoffset() == timedelta(0)
    assert h.created_at.tzinfo == UTC


@pytest.mark.parametrize("field", ["created_at", "updated_at"])
def test_naive_timestamps_rejected(field):
    from datetime import datetime

    with pytest.raises(ValidationError):
        Holding(ticker="TSLA", shares="1", **{field: datetime(2026, 10, 2, 12, 0)})


@pytest.mark.parametrize("extra", ["price", "Ticker", "share", "note"])
def test_unexpected_fields_are_rejected_not_silently_dropped(extra):
    # A misspelled or unsupported field (e.g. "share=") must not vanish without a trace.
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Holding(ticker="TSLA", shares="1", **{extra: "1"})


def test_assigning_an_unknown_attribute_is_rejected():
    holding = make()
    with pytest.raises(ValueError):
        holding.price = Decimal("100")
    assert not hasattr(holding, "price")


@pytest.mark.parametrize("field", ["id", "portfolio_id"])
@pytest.mark.parametrize("raw", ["1", 1.0, True])
def test_ids_must_be_integers(field, raw):
    with pytest.raises(ValidationError):
        Holding(ticker="TSLA", shares="1", **{field: raw})


# --- Assignment after construction is validated (validate_assignment=True) ---


def test_assigned_ticker_is_normalized():
    holding = make()
    holding.ticker = " spy "
    assert holding.ticker == "SPY"


@pytest.mark.parametrize("raw", ["", "1ABC", "TS LA", "ABCDEFGHIJK", "TSLA$", None, 5])
def test_invalid_assigned_ticker_is_rejected_and_value_kept(raw):
    holding = make()
    with pytest.raises(ValidationError):
        holding.ticker = raw
    assert holding.ticker == "TSLA"


@pytest.mark.parametrize(
    "raw", [Decimal("0"), Decimal("-1"), Decimal("0.0000001"), Decimal("NaN"), 0.1, True]
)
def test_invalid_assigned_shares_are_rejected_and_value_kept(raw):
    holding = make(shares="2")
    with pytest.raises(ValidationError):
        holding.shares = raw
    assert holding.shares == Decimal("2")


def test_assigned_timestamp_must_be_timezone_aware():
    holding = make()
    with pytest.raises(ValidationError):
        holding.created_at = datetime(2026, 1, 1)
    holding.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    assert holding.created_at.utcoffset() == timedelta(0)
