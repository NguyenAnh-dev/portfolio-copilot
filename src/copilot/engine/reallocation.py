"""Reallocation what-if on an in-memory copy (PLAN section 6, "Hypothetical backtest and
reallocation rules", data rules 3-8; section 7, `simulate_reallocation`).

    shares_sold   = shares | fraction x shares held | dollars / sell_price
    proceeds      = shares_sold x sell_price
    shares_bought = proceeds / buy_price

Both prices are the RAW closes on one caller-chosen `session` (normally from `valuation_session`
over the holdings, the buy tickers and the benchmark); a later or earlier bar is never used. There
are no fees, taxes or slippage. Trades are applied in order to the state left by the previous one,
so a fraction is a fraction of the shares held at that point, and a ticker bought by one trade may
be sold by a later one. Selling a ticker not held at that point raises `NotHeld`; selling more
than is held raises `InvalidAmount`. Selling exactly everything removes the position.

Arithmetic is exact. Shares, proceeds and values are `Fraction`s (a float price is an exact
fraction), so value is conserved exactly; share counts are reported exactly and never rounded,
and each value, total, weight and proceeds is rounded to float64 once. A bought share count need
not fit the 6-decimal `Holding` rule, so the after portfolio is a tuple of `ScenarioPosition`s.

Trade accounting that cannot be represented raises `InvalidAmount` ("not representable", naming
the ticker): proceeds, or a value or weight of the after positions, that is not a finite positive
float64. Errors of the before valuation, alignment, risk and performance keep their own types.

Extreme amounts. A `Trade` accepts any finite positive Decimal, and an exact Fraction of
Decimal("1e999999999999999999") would need 10**18 digits. So before any Fraction of an amount is
built, its magnitude is bracketed by powers of two (`_decimal_bounds`) and compared with the held
shares or value: an amount that is certainly more than is held is an oversell, and proceeds that
are certainly below 2**-1075 (half the smallest float64, which rounds to 0) are not
representable. Neither is a cap: anything not decided with certainty, including every case near
either edge, goes through the exact arithmetic, which decides it, and an amount that reaches it has
a bounded exponent. Diagnostic messages show exact quantities, and amounts longer than 40
characters, approximately (`_approx`, 7 significant digits in Decimal, never through float), so
an `InvalidAmount` message stays below 300 characters. Rounding an amount just below 10**(Emax + 1)
carries past Decimal's maximum exponent; `_approx` then prints 1.000000E+(exponent + 1) directly.

Identical dates. `align()` and `performance_window()` run ONCE over the union of held and bought
tickers (held first, in holding order, then buy tickers in trade order), and both scenarios are
computed from those two results with the approved `risk()`, `performance()` and
`concentration()`. A ticker with a shorter or gappier history therefore shortens both sides, even
when it is sold out or only bought. The keyword-only `benchmark` (default None) joins those same two
calls after the buy tickers, unless it is already listed, so a benchmark gap or late start shortens
both sides too; it is never a position and needs no price on the session. A benchmark with no
series raises `DataUnavailable`. Series for other tickers are ignored. The warnings of the two
window functions are returned unchanged, alignment first; each scenario's `risk()` warnings stay on
its `Risk`.

After positions list the tickers held before, in before order, that are still held, then tickers
not held before, in the order each was first bought.

The holdings, trades and series are only read.
"""

import decimal
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pandas as pd

from copilot.domain import Holding, Trade
from copilot.engine.alignment import (
    DataUnavailable,
    EngineError,
    EngineWarning,
    PerformanceResult,
    PerformanceWindow,
    RiskWindow,
    align,
    performance_window,
)
from copilot.engine.concentration import Concentration, concentration
from copilot.engine.performance import Performance, performance
from copilot.engine.risk import Risk, risk
from copilot.engine.valuation import valuation
from copilot.market_data.provider import PriceSeries

NOT_HELD = "NOT_HELD"
INVALID_AMOUNT = "INVALID_AMOUNT"

NO_COSTS = "No fees, taxes or slippage are included."

# log2(10) = 3.32192809... is bracketed by two integer-over-10000 constants (as in valuation.py),
# so power-of-two bounds on 10**n are exact integer arithmetic for any exponent n.
_LOG2_10_DEN = 10_000
_LOG2_10_LOW = 33_219  # 3.3219 < log2(10)
_LOG2_10_HIGH = 33_220  # 3.3220 > log2(10)
# A positive exact value at or below 2**-1075 (half the smallest float64) rounds to 0.
_UNDERFLOW_EXPONENT = -1075

_MAX_AMOUNT_TEXT = 40
_APPROX_CONTEXT = decimal.Context(
    prec=7, Emax=decimal.MAX_EMAX, Emin=decimal.MIN_EMIN, rounding=decimal.ROUND_HALF_EVEN
)


class NotHeld(EngineError):
    """A trade sells a ticker that is not held when the trade is applied."""

    code = NOT_HELD


class InvalidAmount(EngineError):
    """A trade sells more than is held when it is applied."""

    code = INVALID_AMOUNT


@dataclass(frozen=True)
class ExecutedTrade:
    """One trade as valued on the session. Prices are raw closes."""

    sell_ticker: str
    buy_ticker: str
    shares_sold: Fraction
    sell_price: float
    proceeds: float
    shares_bought: Fraction
    buy_price: float


@dataclass(frozen=True)
class ScenarioPosition:
    ticker: str
    shares: Fraction  # exact
    price: float  # raw close on the session
    value: float
    weight: float


@dataclass(frozen=True, eq=False)
class Scenario:
    """One portfolio on the shared windows. `performance` is None when it is unavailable."""

    positions: tuple[ScenarioPosition, ...]
    total_value: float
    risk: Risk
    performance: Performance | None
    concentration: Concentration


@dataclass(frozen=True, eq=False)
class Reallocation:
    session: date
    trades: tuple[ExecutedTrade, ...]
    before: Scenario
    after: Scenario
    risk_window: RiskWindow
    performance_window: PerformanceWindow | None
    assumptions: tuple[str, ...]
    warnings: tuple[EngineWarning, ...]


def _duplicates(tickers: Sequence[str]) -> list[str]:
    return sorted({t for t in tickers if tickers.count(t) > 1})


def _approx(exact: Fraction | Decimal) -> str:
    """`about X` with 7 significant digits, computed in Decimal (never via float)."""
    try:
        if isinstance(exact, Fraction):
            value = _APPROX_CONTEXT.divide(Decimal(exact.numerator), Decimal(exact.denominator))
        else:
            value = _APPROX_CONTEXT.plus(exact)
    except decimal.Overflow:
        # Only a carry can overflow here: 9.9999999...E+Emax rounds up to 1.000000E+(Emax + 1),
        # which Decimal cannot represent. Print that value with a plain-integer exponent.
        if not isinstance(exact, Decimal):
            raise
        return f"about 1.000000E+{exact.adjusted() + 1}"
    return f"about {value:.7G}"


def _amount_text(amount: Decimal) -> str:
    """The requested amount as given when short, else approximately."""
    text = str(amount)
    return text if len(text) <= _MAX_AMOUNT_TEXT else _approx(amount)


def _to_float(exact: Fraction, what: str) -> float:
    """The correctly rounded float64 of an exact positive value; InvalidAmount if it is not a
    finite positive float64 (trade accounting only)."""
    try:
        value = float(exact)
    except OverflowError:
        value = math.inf
    if not (math.isfinite(value) and value > 0.0):
        raise InvalidAmount(
            f"{what} is not representable as a finite positive float64 ({_approx(exact)})."
        )
    return value


def _pow10_bounds(n: int) -> tuple[int, int]:
    """Integers (lo, hi) with 2**lo <= 10**n <= 2**hi, exact for any n."""
    low, high = (_LOG2_10_LOW, _LOG2_10_HIGH) if n >= 0 else (_LOG2_10_HIGH, _LOG2_10_LOW)
    return (n * low) // _LOG2_10_DEN, -((-n * high) // _LOG2_10_DEN)


def _decimal_bounds(amount: Decimal) -> tuple[int, int]:
    """Integers (lo, hi) with 2**lo <= amount < 2**hi, from the exponent alone (no Fraction)."""
    a = amount.adjusted()  # 10**a <= amount < 10**(a + 1)
    return _pow10_bounds(a)[0], _pow10_bounds(a + 1)[1]


def _fraction_bounds(x: Fraction) -> tuple[int, int]:
    """Integers (lo, hi) with 2**lo < x < 2**hi for x > 0, from the bit lengths."""
    shift = x.numerator.bit_length() - x.denominator.bit_length()
    return shift - 1, shift + 1


def _prices(
    frames: dict[str, pd.DataFrame], tickers: Sequence[str], session: date
) -> dict[str, float]:
    """Raw closes on `session`; DataUnavailable names every ticker without one. Never filled."""
    stamp = pd.Timestamp(session)
    missing = [t for t in tickers if t not in frames or stamp not in frames[t].index]
    if missing:
        raise DataUnavailable(
            f"No price on {session} for {', '.join(missing)}; a price is never filled in or "
            "substituted."
        )
    return {t: float(frames[t].at[stamp, "close"]) for t in tickers}


def _apply(
    state: dict[str, Fraction], trade: Trade, number: int, prices: dict[str, float]
) -> ExecutedTrade:
    """Apply one trade to `state` (ticker -> exact shares), in place."""
    sell, buy = trade.sell_ticker, trade.buy_ticker
    if sell not in state:
        raise NotHeld(
            f"Trade {number} sells {sell}, which is not held at that point; held: "
            f"{', '.join(state)}."
        )
    held = state[sell]
    sell_price = Fraction(prices[sell])
    held_value = held * sell_price

    def oversell() -> InvalidAmount:
        return InvalidAmount(
            f"Trade {number} sells {requested} of {sell}, more than the shares held at that point "
            f"({_approx(held)}, worth {_approx(held_value)})."
        )

    def too_small() -> InvalidAmount:
        return InvalidAmount(
            f"The proceeds value of trade {number} ({requested} of {sell}) is not representable "
            f"as a finite positive float64: it is below 2**{_UNDERFLOW_EXPONENT}."
        )

    # Decide certain outcomes from magnitudes before any Fraction of the amount is built:
    # amount >= 2**lo, and proceeds < 2**(upper bound) (see the module docstring).
    if trade.shares is not None:
        requested = f"{_amount_text(trade.shares)} shares"
        lo, hi = _decimal_bounds(trade.shares)
        if lo >= _fraction_bounds(held)[1]:
            raise oversell()
        if hi + _fraction_bounds(sell_price)[1] <= _UNDERFLOW_EXPONENT:
            raise too_small()
        sold = Fraction(trade.shares)
    elif trade.fraction is not None:
        requested = f"a fraction {_amount_text(trade.fraction)}"
        _, hi = _decimal_bounds(trade.fraction)
        if hi + _fraction_bounds(held_value)[1] <= _UNDERFLOW_EXPONENT:
            raise too_small()
        sold = Fraction(trade.fraction) * held
    else:
        requested = f"{_amount_text(trade.dollars)} dollars"
        lo, hi = _decimal_bounds(trade.dollars)
        if lo >= _fraction_bounds(held_value)[1]:
            raise oversell()
        if hi <= _UNDERFLOW_EXPONENT:
            raise too_small()
        sold = Fraction(trade.dollars) / sell_price
    if sold > held:
        raise oversell()

    proceeds = sold * sell_price
    bought = proceeds / Fraction(prices[buy])
    if sold == held:
        del state[sell]
    else:
        state[sell] = held - sold
    state[buy] = state.get(buy, Fraction(0)) + bought
    return ExecutedTrade(
        sell_ticker=sell,
        buy_ticker=buy,
        shares_sold=sold,
        sell_price=prices[sell],
        proceeds=_to_float(
            proceeds, f"The proceeds value of trade {number} ({requested} of {sell})"
        ),
        shares_bought=bought,
        buy_price=prices[buy],
    )


def _scenario(
    positions: tuple[ScenarioPosition, ...],
    total_value: float,
    returns: pd.DataFrame,
    perf: PerformanceResult,
) -> Scenario:
    weights = {p.ticker: p.weight for p in positions}
    tickers = list(weights)
    scenario_performance = None
    if perf.window is not None:
        scenario_performance = performance(weights, perf.window, perf.returns[tickers])
    return Scenario(
        positions=positions,
        total_value=total_value,
        risk=risk(weights, returns[tickers]),
        performance=scenario_performance,
        concentration=concentration(weights),
    )


def simulate(
    holdings: Sequence[Holding],
    trades: Sequence[Trade],
    series: Sequence[PriceSeries],
    start: date,
    end: date,
    session: date,
    *,
    benchmark: str | None = None,
) -> Reallocation:
    """Before and after metrics of a hypothetical reallocation, on identical windows.

    See the module docstring for the trade arithmetic, the windows and the ordering. Raises
    `ValueError` for no trades, no or duplicate holdings, or duplicate series tickers;
    `DataUnavailable` for a held or bought ticker with no price on `session`, or a benchmark with
    no series; `NotHeld` and
    `InvalidAmount` for trades that cannot be applied or whose accounting is not representable;
    `InsufficientHistory` from `align()`. Other errors of `valuation()`, `risk()` and
    `performance()` propagate unchanged.
    """
    holdings = tuple(holdings)
    trades = tuple(trades)
    series = tuple(series)
    if not trades:
        raise ValueError("at least one trade is required")
    if not holdings:
        raise ValueError("at least one holding is required")
    duplicated = _duplicates([h.ticker for h in holdings])
    if duplicated:
        raise ValueError(f"duplicate holdings: {duplicated}")
    duplicated = _duplicates([s.ticker for s in series])
    if duplicated:
        raise ValueError(f"duplicate series tickers: {duplicated}")

    held_before = [h.ticker for h in holdings]
    involved = list(held_before)
    for trade in trades:
        if trade.buy_ticker not in involved:
            involved.append(trade.buy_ticker)
    frames = {s.ticker: s.to_frame() for s in series}
    prices = _prices(frames, involved, session)
    window_tickers = list(involved)
    if benchmark is not None and benchmark not in window_tickers:
        if benchmark not in frames:
            raise DataUnavailable(
                f"No price series for the benchmark {benchmark}; a series is never substituted."
            )
        window_tickers.append(benchmark)

    # The before scenario is exactly what valuation() gives for the saved holdings.
    before_value = valuation(holdings, series, session)
    before_positions = tuple(
        ScenarioPosition(p.ticker, Fraction(p.shares), p.price, p.value, p.weight)
        for p in before_value.positions
    )

    # Apply the trades to an in-memory copy, exactly.
    state = {h.ticker: Fraction(h.shares) for h in holdings}
    executed = tuple(_apply(state, t, i, prices) for i, t in enumerate(trades, start=1))
    new_tickers = [t for t in involved if t not in held_before]
    after_order = [t for t in held_before if t in state] + [t for t in new_tickers if t in state]

    exact_values = {t: state[t] * Fraction(prices[t]) for t in after_order}
    exact_total = sum(exact_values.values(), Fraction(0))
    after_total = _to_float(exact_total, "The total market value after the trades")
    after_positions = tuple(
        ScenarioPosition(
            ticker=t,
            shares=state[t],
            price=prices[t],
            value=_to_float(exact_values[t], f"The value of {t} after the trades"),
            weight=_to_float(exact_values[t] / exact_total, f"The weight of {t} after the trades"),
        )
        for t in after_order
    )

    # One alignment and one performance window over every ticker in both portfolios (and the
    # benchmark, when one is given).
    window_series = [s for t in window_tickers for s in series if s.ticker == t]
    alignment = align(window_series, start, end)
    perf = performance_window(window_series, start, end)

    return Reallocation(
        session=session,
        trades=executed,
        before=_scenario(before_positions, before_value.total_value, alignment.returns, perf),
        after=_scenario(after_positions, after_total, alignment.returns, perf),
        risk_window=alignment.risk_window,
        performance_window=perf.window,
        assumptions=(
            NO_COSTS,
            f"Both legs of every trade are valued at the raw close on {session.isoformat()}.",
        ),
        warnings=alignment.warnings + perf.warnings,
    )
