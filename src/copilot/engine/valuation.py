"""Market value and weights at the valuation session (PLAN section 6, rules 5-7).

    value_i = shares_i x raw close_i on the valuation session
    w_i     = value_i / sum(value)

The caller chooses the session (normally from `valuation_session`, which owns the completed-session
and 5-session rules and their warnings). This module prices every holding on exactly that session
with the raw close, never the adjusted close, and does not re-check the session itself: a date with
no bar, including a weekend, is simply "no price".

Nothing here carries a price forward, fills a gap, or substitutes another security. A held ticker
with no series, or no bar on the session, raises `DataUnavailable`. Series for tickers that are not
held (a benchmark, a reallocation buy ticker) are never valued, but duplicate series tickers are
rejected whether or not the ticker is held, as in `copilot.engine.alignment`.

Arithmetic. Shares are exact `Decimal`s and prices are float64, and a valid share count can lie far
outside the float64 range. Each product, the sum of the products, and each weight are therefore
computed exactly, as `Fraction`s, and each output is converted to float64 once, by Python's
correctly rounded (round to nearest, ties to even) `float(Fraction)`. No intermediate rounding can
move a result across the overflow edge, the underflow edge, or onto a neighbouring float64. There
is no display rounding or quantization.

A result is returned only when every position value, the total and every weight is a finite,
positive float64. Otherwise `ValueError` is raised ("... is not representable ..."), naming the
ticker for a value or weight and saying "total" for the total. Nothing is clamped, and a holding is
never dropped or reported as zero. No limit is placed on share counts or prices.

Early rejection. `Decimal("1e999999999999999999")` is a valid share count, and an exact Fraction
of it would need 10**18 digits. A product that cannot possibly be representable is therefore
rejected from its magnitude alone, before any Fraction is built (see `_certainly_unrepresentable`).
That check is deliberately conservative: anything it cannot conclusively reject, including every
value near either edge of the float64 range, goes through the exact conversion, which decides it.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pandas as pd

from copilot.domain import Holding
from copilot.engine.alignment import DataUnavailable
from copilot.market_data.provider import PriceSeries

# log2(10) = 3.32192809... is bracketed by two integer-over-10000 constants, so the bounds below
# are exact integer comparisons with no floating-point error, whatever the size of the exponent.
_LOG2_10_DEN = 10_000
_LOG2_10_LOW = 33_219  # 3.3219 < log2(10)
_LOG2_10_HIGH = 33_220  # 3.3220 > log2(10)

# float64 limits, as powers of two. A real product at or above 2**1024 rounds to infinity (the
# overflow midpoint, just below 2**1024, is the exact conversion's business). A real product below
# 2**-1075, half the smallest positive float64 (2**-1074), rounds to zero.
_OVERFLOW_EXPONENT = 1024
_UNDERFLOW_EXPONENT = -1075


@dataclass(frozen=True)
class PositionValue:
    """One holding at the valuation session. `price` is the raw close."""

    ticker: str
    shares: Decimal
    price: float
    value: float
    weight: float


@dataclass(frozen=True)
class Valuation:
    """Positions in holding order, and the total market value they sum to."""

    session: date
    total_value: float
    positions: tuple[PositionValue, ...]


def _duplicates(tickers: Sequence[str]) -> list[str]:
    return sorted({t for t in tickers if tickers.count(t) > 1})


def _finite_positive(x: float) -> bool:
    return math.isfinite(x) and x > 0.0


def _unrepresentable(what: str, detail: str) -> ValueError:
    return ValueError(f"{what} is not representable as a finite positive float64 ({detail}).")


def _to_float(exact: Fraction) -> float:
    """The correctly rounded float64 of an exact value; `inf` when it overflows."""
    try:
        return float(exact)
    except OverflowError:
        return math.inf


def _certainly_unrepresentable(shares: Decimal, price: float) -> bool:
    """True only when shares x price is certainly not a finite positive float64.

    Let a = shares.adjusted(), so 10**a <= shares < 10**(a+1), and let price = m x 2**e with
    0.5 <= m < 1 (`math.frexp`), so 2**(e-1) <= price < 2**e. Then
        10**a x 2**(e-1)  <=  shares x price  <  10**(a+1) x 2**e.
    * Overflow: if the lower bound is at least 2**1024, so is the product. Needs a >= 0; for a < 0
      the shares are below 1 and the product is below the price, so it cannot overflow.
    * Zero: if the upper bound is at most 2**-1075, the product is below half the smallest positive
      float64 and rounds to zero.
    10**n is bounded by 2**(n x log2(10)) using integer constants just below and above log2(10),
    chosen by the sign of n so each bound stays valid. All comparisons are exact integer
    arithmetic scaled by 10000, so they are correct for any exponent, however large. Products that
    fall between the two bounds are left to the exact conversion.
    """
    _, exponent = math.frexp(price)
    a = shares.adjusted()
    if a >= 0 and a * _LOG2_10_LOW + _LOG2_10_DEN * (exponent - 1) >= (
        _LOG2_10_DEN * _OVERFLOW_EXPONENT
    ):
        return True
    b = a + 1
    upper = b * (_LOG2_10_HIGH if b >= 0 else _LOG2_10_LOW)
    return upper + _LOG2_10_DEN * exponent <= _LOG2_10_DEN * _UNDERFLOW_EXPONENT


def valuation(
    holdings: Sequence[Holding], series: Sequence[PriceSeries], session: date
) -> Valuation:
    """Value `holdings` at the raw close on `session`.

    Raises `ValueError` for empty holdings, duplicate tickers (in holdings or in series), and any
    product, total or weight that is not a finite, positive float64. Raises `DataUnavailable`
    naming every held ticker that has no series or no bar on `session`. The holdings and series
    are only read.
    """
    holdings = tuple(holdings)
    series = tuple(series)
    if not holdings:
        raise ValueError("at least one holding is required")
    duplicated = _duplicates([h.ticker for h in holdings])
    if duplicated:
        raise ValueError(f"duplicate holdings: {duplicated}")
    duplicated = _duplicates([s.ticker for s in series])
    if duplicated:
        raise ValueError(f"duplicate series tickers: {duplicated}")

    stamp = pd.Timestamp(session)
    frames = {s.ticker: s.to_frame() for s in series}
    prices: dict[str, float] = {}
    missing: list[str] = []
    for h in holdings:
        frame = frames.get(h.ticker)
        if frame is None or stamp not in frame.index:
            missing.append(h.ticker)
        else:
            prices[h.ticker] = float(frame.at[stamp, "close"])
    if missing:
        raise DataUnavailable(
            f"No price on {session} for {', '.join(missing)}; a price is never filled in or "
            "substituted."
        )

    # Exact products (a float is an exact fraction), each converted to float64 once.
    exact: list[Fraction] = []
    values: list[float] = []
    for h in holdings:
        price = prices[h.ticker]
        detail = f"{h.shares} shares x {price!r} on {session}"
        # A validated Holding always has finite positive shares; a bypassed one is rejected here.
        if not h.shares.is_finite() or h.shares <= 0 or _certainly_unrepresentable(h.shares, price):
            raise _unrepresentable(f"The value of {h.ticker}", detail)
        product = Fraction(h.shares) * Fraction(price)
        value = _to_float(product)
        if not _finite_positive(value):
            raise _unrepresentable(f"The value of {h.ticker}", detail)
        exact.append(product)
        values.append(value)

    exact_total = sum(exact, Fraction(0))
    total = _to_float(exact_total)
    if not _finite_positive(total):
        raise _unrepresentable("The total market value", f"as of {session}")

    weights: list[float] = []
    for h, product, value in zip(holdings, exact, values, strict=True):
        weight = _to_float(product / exact_total)
        if not _finite_positive(weight):
            raise _unrepresentable(
                f"The weight of {h.ticker}", f"its value is {value!r} of a total of {total!r}"
            )
        weights.append(weight)

    positions = tuple(
        PositionValue(h.ticker, h.shares, prices[h.ticker], value, weight)
        for h, value, weight in zip(holdings, values, weights, strict=True)
    )
    return Valuation(session, total, positions)
