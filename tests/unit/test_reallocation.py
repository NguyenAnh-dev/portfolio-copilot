"""Task 3.8 (stage 1): reallocation what-if on an in-memory copy, both legs valued at one session,
identical risk and performance windows before and after (PLAN section 6, "Hypothetical backtest and
reallocation rules", data rules 3-8; section 7, `simulate_reallocation`).

Interface these tests encode (proposed, Q1-Q10; awaiting approval)
------------------------------------------------------------------
    simulate(holdings, trades, series, start, end, session) -> Reallocation
                                                          # copilot.engine.reallocation
    Trade(sell_ticker, buy_ticker, shares=None, fraction=None, dollars=None)   # copilot.domain

* `holdings`: the saved holdings (`Holding`), only read. `trades`: a non-empty sequence of `Trade`.
* `series`: `PriceSeries` for at least every held ticker and every buy ticker; others are ignored.
* `start`, `end`: the requested window, as for `align()` and `performance_window()`.
* `session`: the valuation session, chosen by the caller (as for `valuation()`).
* `Reallocation.session`: date. `.trades`: tuple of `ExecutedTrade`, in input order.
* `Reallocation.before`, `.after`: `Scenario`.
* `Reallocation.risk_window`: `RiskWindow`; `.performance_window`: `PerformanceWindow` or None.
* `Reallocation.assumptions`: tuple of str. `.warnings`: tuple of `EngineWarning`.
* `ExecutedTrade`: sell_ticker, buy_ticker, shares_sold (Fraction), sell_price (float, raw close),
  proceeds (float), shares_bought (Fraction), buy_price (float, raw close).
* `Scenario`: positions (tuple of `ScenarioPosition`), total_value (float), risk (`Risk`, Task
  3.5), performance (`Performance` (Task 3.4) or None), concentration (`Concentration`, Task 3.6).
* `ScenarioPosition`: ticker, shares (Fraction, exact), price (raw close), value, weight (floats).
* Errors: `NotHeld` (code NOT_HELD) and `InvalidAmount` (code INVALID_AMOUNT), both `EngineError`
  subclasses exported by `copilot.engine.reallocation`; `DataUnavailable` and `InsufficientHistory`
  from `copilot.engine.alignment`.

Proposed decisions (Q1-Q10; recorded as recommended, pending the user's approval)
---------------------------------------------------------------------------------
Q1 `simulate()` takes price series and does the alignment itself, unlike `compare()`. The windows
   must cover every ticker in BOTH portfolios, and the after portfolio exists only inside
   `simulate()`, so it calls `align()` and `performance_window()` once over the union of held and
   bought tickers and uses those two results for both sides. The session is passed in, as for
   `valuation()`. Task 3.9 chooses it with `valuation_session()` over the holdings, the buy tickers
   and the benchmark (data rule 5). Both legs of every trade use that one session's raw close. A
   later or earlier bar of either ticker is never used.
Q2 `Trade` lives in `copilot.domain` (the plan lists it there): a frozen pydantic model. Tickers are
   normalized exactly as in `Holding`. Exactly one of shares, fraction or dollars is given. Amounts
   accept str, int or Decimal, as `Holding.shares` does (a float or bool is rejected, so 0.1 is
   never a binary approximation). Each amount must be finite and > 0, and the fraction must be at
   most 1. No decimal-place limit applies to amounts. A trade whose sell and buy tickers are the
   same is rejected. Construction errors are pydantic `ValidationError` (a `ValueError`); the tool
   layer (Task 5.1) maps them to INVALID_AMOUNT.
Q3 Arithmetic is exact, as in `valuation()`. For a shares trade, shares_sold = shares. For a
   fraction trade, shares_sold = fraction x shares held. For a dollars trade,
   shares_sold = dollars / sell_price. Then proceeds = shares_sold x sell_price and
   shares_bought = proceeds / buy_price. These are exact Fractions, and share counts are reported
   as Fractions, never rounded. Values, totals and weights are each rounded to float64 once, so
   value is conserved exactly before rounding. Bought shares need not fit the 6-decimal `Holding`
   rule (2500 / 560 = 125/28), so after positions are `ScenarioPosition`s, not `Holding`s.
Q4 Trades are applied in order to the in-memory state left by the previous trade. A fraction refers
   to the shares held at that point. A ticker bought by an earlier trade may be sold by a later one.
   Selling a ticker that is not held at that point raises `NotHeld`, whose message names it and the
   tickers held then. Selling more than is held at that point raises `InvalidAmount` (ticker named),
   including a cumulative oversell across trades. Selling exactly everything is valid.
Q5 A fully sold ticker is removed from the after positions, its weight and its risk contribution.
   It stays in both windows because it is in the before portfolio.
Q6 (approved by the user) After positions list the tickers held before, in before order, that are
   still held, then tickers not held before, in the order each was first bought. The order does
   not depend on trade history: a ticker sold out and bought back returns to its own place.
Q7 Windows are computed over held tickers plus buy tickers only. Series for other tickers (a
   benchmark, say) are ignored, as `valuation()` ignores unheld series. Duplicate series tickers are
   rejected. A held or bought ticker with no series or no bar on the session raises
   `DataUnavailable`, naming it. Fewer than 60 common returns raises `InsufficientHistory` (from
   `align()`).
Q8 Warnings. `Reallocation.warnings` holds the warnings of `align()`, then those of
   `performance_window()`, unchanged and in that order. These explain any shortened, gapped or
   unavailable window (for example WINDOW_SHORTENED naming the destination). Each scenario's
   `risk()` warnings stay on `before.risk` and `after.risk`. `simulate()` adds no warning code of
   its own.
Q9 An empty trade list is a plain `ValueError` ("at least one trade"). Each error test below
   injects one defect, so no check order is pinned.
Q10 (exact sentences approved by the user) `assumptions` is exactly
   ("No fees, taxes or slippage are included.",
    "Both legs of every trade are valued at the raw close on <session ISO date>.")
   where the date is the valuation session, not the window end.

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* `S` is the list of XNYS sessions of 2024: S[0] = 2024-01-02, S[20] = 01-31, S[21] = 02-01,
  S[30] = 02-14, S[31] = 02-15, S[50] = 03-14, S[60] = 03-28, S[98] = 05-22, S[99] = 05-23.
* Fixture series have bars on S[0]..S[99] (or the stated subset). The RAW close is a constant per
  ticker (A 250, B 400, C 560, D 300), so valuation is hand-checkable. The ADJUSTED close starts at
  100 and moves by +amp on odd k and -amp on even k (A 1%, B 0.5%, C 2%, D 1.5%). Every ticker
  moves in the same direction each day, so no portfolio is constant. Because the adjusted close is
  near 100, using it for valuation instead of the raw close would give visibly wrong values.
* Sample variance of n alternating returns of +/-a with p "+" and q "-" (p - q = 1, n = p + q):
  mean = a/n, so sum (r - mean)^2 = n a^2 - a^2/n = (n^2 - 1) a^2 / n, and
  var = (n^2 - 1) a^2 / (n (n - 1)) = (n + 1) a^2 / n. Volatility = sqrt(252 x var).
* Hand-computed examples use abs=1e-6, identities rel=1e-9 / abs=1e-12 (PLAN section 6, rule 8).
  No float is compared for exact equality; exact Fractions (share counts) are.
"""

import json
import math
import re
import subprocess
import sys
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pandas as pd
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from copilot.domain import Holding, Trade
from copilot.engine.alignment import (
    DATA_QUALITY,
    DROPPED_OBSERVATIONS,
    PERFORMANCE_SUBWINDOW,
    PERFORMANCE_UNAVAILABLE,
    WINDOW_SHORTENED,
    DataUnavailable,
    InsufficientHistory,
    PerformanceWindow,
    RiskWindow,
    align,
    performance_window,
)
from copilot.engine.performance import performance
from copilot.engine.reallocation import (
    INVALID_AMOUNT,
    NOT_HELD,
    InvalidAmount,
    NotHeld,
    simulate,
)
from copilot.engine.risk import risk
from copilot.engine.valuation import valuation
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C, D = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO", "DDD.DEMO"
CLOSE = {A: 250.0, B: 400.0, C: 560.0, D: 300.0}
AMP = {A: 0.01, B: 0.005, C: 0.02, D: 0.015}
HAND = {"abs": 1e-6}
IDENTITY = {"rel": 1e-9, "abs": 1e-12}


def make_series(
    ticker: str,
    first: int = 0,
    last: int = 99,
    missing: tuple[int, ...] = (),
    close: float | None = None,
    close_on: dict[int, float] | None = None,
) -> PriceSeries:
    """Bars on S[first]..S[last] except `missing`.

    Raw close: `close` (default CLOSE[ticker]) on every bar, overridden per k by `close_on`.
    Adjusted close: 100 on S[first], then x(1 + amp) on odd k and x(1 - amp) on even k. The path
    is computed through missing bars, so the bars that remain are an unbroken path with gaps.
    """
    amp = AMP[ticker]
    base_close = CLOSE[ticker] if close is None else close
    adj, ks, closes, adjs = 100.0, [], [], []
    for k in range(first, last + 1):
        if k > first:
            adj *= 1 + amp if k % 2 == 1 else 1 - amp
        if k in missing:
            continue
        ks.append(k)
        adjs.append(adj)
        closes.append((close_on or {}).get(k, base_close))
    frame = pd.DataFrame(
        {"close": closes, "adj_close": adjs}, index=pd.DatetimeIndex([S[k] for k in ks])
    )
    return PriceSeries(ticker, "synthetic-test", frame)


def standard_series(*tickers: str) -> list[PriceSeries]:
    return [make_series(t) for t in tickers]


def hold(**shares: str) -> list[Holding]:
    """hold(A="20", B="5") -> [Holding(AAA.DEMO, 20), Holding(BBB.DEMO, 5)], in that order."""
    names = {"A": A, "B": B, "C": C, "D": D}
    return [Holding(ticker=names[k], shares=v) for k, v in shares.items()]


def run(holdings, trades, series=None, start=0, end=99, session=99):
    if series is None:
        series = standard_series(A, B, C, D)
    return simulate(holdings, trades, series, S[start], S[end], S[session])


def position(scenario, ticker):
    matches = [p for p in scenario.positions if p.ticker == ticker]
    assert len(matches) == 1, f"expected one {ticker} position, got {scenario.positions}"
    return matches[0]


def weights_of(scenario) -> dict[str, float]:
    return {p.ticker: p.weight for p in scenario.positions}


def codes(result) -> list[str]:
    return [w.code for w in result.warnings]


def vol(variance: float) -> float:
    return math.sqrt(252 * variance)


# --- valuation of both legs (hand-computed) -----------------------------------------------------


def test_selling_half_a_holding_into_a_new_ticker_mirrors_the_plan_walkthrough():
    # Holdings A 20 shares, B 5. Raw closes on S[99]: A 250, B 400, C 560 (C not held).
    #   before: A 20 x 250 = 5000, B 5 x 400 = 2000, total 7000
    #           wA = 5000/7000 = 5/7 = 0.7142857, wB = 2/7 = 0.2857143
    # Trade: sell fraction 0.5 of A, buy C.
    #   shares_sold   = 0.5 x 20 = 10
    #   proceeds      = 10 x 250 = 2500
    #   shares_bought = 2500 / 560 = 125/28 = 4.4642857   (the plan's "4.4643 SPY at $560")
    #   after: A 10 x 250 = 2500, B 2000, C 125/28 x 560 = 2500, total 7000 (conserved)
    #          wA = wC = 2500/7000 = 5/14 = 0.3571429, wB = 2/7 = 0.2857143
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")])

    trade = result.trades[0]
    assert (trade.sell_ticker, trade.buy_ticker) == (A, C)
    assert trade.shares_sold == Fraction(10)
    assert trade.sell_price == pytest.approx(250.0, **HAND)
    assert trade.proceeds == pytest.approx(2500.0, **HAND)
    assert trade.shares_bought == Fraction(125, 28)
    assert trade.buy_price == pytest.approx(560.0, **HAND)

    assert result.before.total_value == pytest.approx(7000.0, **HAND)
    assert [p.ticker for p in result.before.positions] == [A, B]
    assert weights_of(result.before) == pytest.approx({A: 0.7142857, B: 0.2857143}, **HAND)

    assert result.after.total_value == pytest.approx(7000.0, **HAND)
    assert [p.ticker for p in result.after.positions] == [A, B, C]
    assert position(result.after, A).shares == Fraction(10)
    assert position(result.after, B).shares == Fraction(5)
    assert position(result.after, C).shares == Fraction(125, 28)
    assert position(result.after, C).value == pytest.approx(2500.0, **HAND)
    assert weights_of(result.after) == pytest.approx(
        {A: 0.3571429, B: 0.2857143, C: 0.3571429}, **HAND
    )


def test_concentration_is_computed_for_both_sides():
    # Same trade as the walkthrough test.
    #   before HHI = (5/7)^2 + (2/7)^2 = 25/49 + 4/49 = 29/49 = 0.5918367 ; N = 49/29 = 1.6896552
    #   after  HHI = 2 x (5/14)^2 + (2/7)^2 = 50/196 + 16/196 = 66/196 = 33/98 = 0.3367347
    #          N = 98/33 = 2.9696970
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")])
    assert result.before.concentration.hhi == pytest.approx(0.5918367, **HAND)
    assert result.before.concentration.effective_positions == pytest.approx(1.6896552, **HAND)
    assert result.after.concentration.hhi == pytest.approx(0.3367347, **HAND)
    assert result.after.concentration.effective_positions == pytest.approx(2.9696970, **HAND)


def test_a_shares_trade_into_a_ticker_already_held_adds_to_that_position():
    # Sell 4 shares of A, buy B (already held, 5 shares).
    #   proceeds = 4 x 250 = 1000 ; shares_bought = 1000 / 400 = 2.5 ; B = 5 + 2.5 = 7.5
    #   after: A 16 x 250 = 4000 (4/7 = 0.5714286), B 7.5 x 400 = 3000 (3/7 = 0.4285714)
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=B, shares="4")])
    assert result.trades[0].shares_sold == Fraction(4)
    assert result.trades[0].proceeds == pytest.approx(1000.0, **HAND)
    assert result.trades[0].shares_bought == Fraction(5, 2)
    assert [p.ticker for p in result.after.positions] == [A, B]
    assert position(result.after, A).shares == Fraction(16)
    assert position(result.after, B).shares == Fraction(15, 2)
    assert weights_of(result.after) == pytest.approx({A: 0.5714286, B: 0.4285714}, **HAND)
    assert result.after.total_value == pytest.approx(7000.0, **HAND)


def test_a_dollars_trade_sells_dollars_over_the_sell_price():
    # Sell $1,000 of B, buy A.
    #   shares_sold = 1000 / 400 = 2.5 ; proceeds = 2.5 x 400 = 1000 ; shares_bought = 1000/250 = 4
    #   after: A 24 x 250 = 6000 (6/7 = 0.8571429), B 2.5 x 400 = 1000 (1/7 = 0.1428571)
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=A, dollars="1000")])
    assert result.trades[0].shares_sold == Fraction(5, 2)
    assert result.trades[0].proceeds == pytest.approx(1000.0, **HAND)
    assert result.trades[0].shares_bought == Fraction(4)
    assert position(result.after, A).shares == Fraction(24)
    assert position(result.after, B).shares == Fraction(5, 2)
    assert weights_of(result.after) == pytest.approx({A: 0.8571429, B: 0.1428571}, **HAND)


def test_both_legs_use_the_raw_close_not_the_adjusted_close():
    # The adjusted closes on S[99] are near 100: A 100 x 1.01^50 x 0.99^49 = 100.506,
    # C 100 x 1.02^50 x 0.98^49 = 100.020. Valuing with them would give proceeds of about 1005
    # and about 10.05 C shares, not 2500 and 125/28.
    series = standard_series(A, B, C)
    # 100 x 1.01^50 x 0.99^49 = 100.5062859 (approved by the user: abs=1e-6, rule 8).
    assert series[0].to_frame()["adj_close"].iloc[-1] == pytest.approx(100.5062859, **HAND)
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)
    assert result.trades[0].proceeds == pytest.approx(2500.0, **HAND)
    assert result.trades[0].shares_bought == Fraction(125, 28)
    assert position(result.before, A).price == pytest.approx(250.0, **HAND)


# --- same valuation session for both legs -------------------------------------------------------


def test_both_legs_are_valued_on_the_given_session_even_when_later_bars_exist():
    # Session S[98] (end S[98]). A's raw close is 250 on S[98] but 300 on S[99]; C's is 560 on
    # S[98] but 999 on S[99]. Only S[98] counts for both legs:
    #   proceeds = 10 x 250 = 2500 (not 3000) ; shares_bought = 2500 / 560 = 125/28 (not /999)
    series = [
        make_series(A, close_on={99: 300.0}),
        make_series(B),
        make_series(C, close_on={99: 999.0}),
    ]
    result = run(
        hold(A="20", B="5"),
        [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")],
        series,
        end=98,
        session=98,
    )
    assert result.session == S[98]
    assert result.trades[0].sell_price == pytest.approx(250.0, **HAND)
    assert result.trades[0].buy_price == pytest.approx(560.0, **HAND)
    assert result.trades[0].shares_bought == Fraction(125, 28)
    assert result.before.total_value == pytest.approx(7000.0, **HAND)  # 20 x 250 + 5 x 400
    assert result.after.total_value == pytest.approx(7000.0, **HAND)


def test_the_session_prices_both_legs_while_the_windows_still_end_at_end():
    # Session S[98] but end S[99]. Prices as in the previous test (A 250 then 300, C 560 then
    # 999). Valuation uses S[98] only:
    #   proceeds = 10 x 250 = 2500 ; shares_bought = 2500 / 560 = 125/28 ; totals 7000
    # The windows use the requested end, S[99], whatever the session:
    #   risk S[1]..S[99] (99 returns), performance S[0]..S[99] (100 sessions)
    # and the assumption names the session date 2024-05-22, not the end 2024-05-23.
    series = [
        make_series(A, close_on={99: 300.0}),
        make_series(B),
        make_series(C, close_on={99: 999.0}),
    ]
    result = run(
        hold(A="20", B="5"),
        [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")],
        series,
        end=99,
        session=98,
    )
    assert result.session == S[98]
    assert result.trades[0].sell_price == pytest.approx(250.0, **HAND)
    assert result.trades[0].buy_price == pytest.approx(560.0, **HAND)
    assert result.trades[0].proceeds == pytest.approx(2500.0, **HAND)
    assert result.trades[0].shares_bought == Fraction(125, 28)
    assert position(result.before, A).price == pytest.approx(250.0, **HAND)
    assert position(result.after, C).price == pytest.approx(560.0, **HAND)
    assert result.before.total_value == pytest.approx(7000.0, **HAND)
    assert result.after.total_value == pytest.approx(7000.0, **HAND)
    assert result.risk_window == RiskWindow(S[1], S[99], 99)
    assert result.performance_window == PerformanceWindow(S[0], S[99], 100)
    assert result.assumptions[1] == (
        "Both legs of every trade are valued at the raw close on 2024-05-22."
    )


def test_a_buy_ticker_with_no_bar_on_the_session_is_data_unavailable_not_carried():
    # C has bars on S[98] and S[0..97] but none on the session S[99]. Neither the S[98] price
    # nor any other is used in its place (data rules 5 and 7).
    series = [make_series(A), make_series(B), make_series(C, missing=(99,))]
    with pytest.raises(DataUnavailable, match=re.escape(C)):
        run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)


def test_a_sell_ticker_with_no_bar_on_the_session_is_data_unavailable():
    series = [make_series(A, missing=(99,)), make_series(B), make_series(C)]
    with pytest.raises(DataUnavailable, match=re.escape(A)):
        run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)


def test_a_buy_ticker_with_no_series_at_all_is_data_unavailable():
    series = standard_series(A, B)  # no C
    with pytest.raises(DataUnavailable, match=re.escape(C)):
        run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)


# --- value conserved ----------------------------------------------------------------------------


def test_total_value_is_conserved_and_after_weights_sum_to_one():
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")])
    assert result.after.total_value == pytest.approx(result.before.total_value, **IDENTITY)
    assert math.fsum(weights_of(result.after).values()) == pytest.approx(1.0, **IDENTITY)
    assert math.fsum(p.value for p in result.after.positions) == pytest.approx(
        result.after.total_value, **IDENTITY
    )


# --- several trades, applied in order -----------------------------------------------------------


def test_a_later_fraction_refers_to_the_shares_left_by_the_earlier_trade():
    # Trade 1: sell 0.5 of A (20) -> B. sold 10, proceeds 2500, B bought 2500/400 = 6.25 -> 11.25
    # Trade 2: sell 0.5 of A (now 10) -> C. sold 5, proceeds 1250, C bought 1250/560 = 125/56
    #   after: A 5 x 250 = 1250 (5/28 = 0.1785714), B 11.25 x 400 = 4500 (9/14 = 0.6428571),
    #          C 125/56 x 560 = 1250 (5/28 = 0.1785714); total 7000
    result = run(
        hold(A="20", B="5"),
        [
            Trade(sell_ticker=A, buy_ticker=B, fraction="0.5"),
            Trade(sell_ticker=A, buy_ticker=C, fraction="0.5"),
        ],
    )
    assert [t.shares_sold for t in result.trades] == [Fraction(10), Fraction(5)]
    assert [t.shares_bought for t in result.trades] == [Fraction(25, 4), Fraction(125, 56)]
    assert [p.ticker for p in result.after.positions] == [A, B, C]
    assert position(result.after, A).shares == Fraction(5)
    assert position(result.after, B).shares == Fraction(45, 4)
    assert weights_of(result.after) == pytest.approx(
        {A: 0.1785714, B: 0.6428571, C: 0.1785714}, **HAND
    )
    assert result.after.total_value == pytest.approx(7000.0, **HAND)


def test_a_ticker_bought_by_one_trade_can_be_sold_by_a_later_one():
    # Trade 1: sell 10 A -> C. proceeds 2500, C bought 125/28 = 4.4642857
    # Trade 2: sell 2 C -> B.  proceeds 2 x 560 = 1120, B bought 1120/400 = 2.8 -> B 7.8
    #   after: A 10 x 250 = 2500 (5/14 = 0.3571429), B 7.8 x 400 = 3120 (0.4457143),
    #          C (125/28 - 2) = 69/28 x 560 = 1380 (0.1971429); 2500 + 3120 + 1380 = 7000
    result = run(
        hold(A="20", B="5"),
        [
            Trade(sell_ticker=A, buy_ticker=C, shares="10"),
            Trade(sell_ticker=C, buy_ticker=B, shares="2"),
        ],
    )
    assert position(result.after, C).shares == Fraction(69, 28)
    assert position(result.after, B).shares == Fraction(39, 5)
    assert weights_of(result.after) == pytest.approx(
        {A: 0.3571429, B: 0.4457143, C: 0.1971429}, **HAND
    )


# --- selling everything, and overselling ----------------------------------------------------------


def test_selling_all_of_a_holding_removes_it_from_the_after_positions_but_not_the_windows():
    # Sell fraction 1 of B (5 x 400 = 2000) -> C: C bought 2000/560 = 25/7 = 3.5714286.
    #   after: A 5000 (5/7 = 0.7142857), C 25/7 x 560 = 2000 (2/7 = 0.2857143). B is gone.
    #   The weights are the same multiset as before, so HHI stays 29/49 = 0.5918367.
    # B is still in the before portfolio, so the windows still cover A, B and C: all have
    # S[0]..S[99], so the risk window is S[1]..S[99] (99 returns) and performance S[0]..S[99].
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, fraction="1")])
    assert result.trades[0].shares_sold == Fraction(5)
    assert result.trades[0].shares_bought == Fraction(25, 7)
    assert [p.ticker for p in result.after.positions] == [A, C]
    assert weights_of(result.after) == pytest.approx({A: 0.7142857, C: 0.2857143}, **HAND)
    assert set(result.after.risk.risk_contributions) == {A, C}
    assert set(result.before.risk.risk_contributions) == {A, B}
    assert result.after.concentration.hhi == pytest.approx(0.5918367, **HAND)
    assert result.risk_window == RiskWindow(S[1], S[99], 99)
    assert result.performance_window == PerformanceWindow(S[0], S[99], 100)


def test_a_sold_out_ticker_with_the_shortest_history_still_limits_both_windows():
    # B lists late, at S[20]; A and C have S[0]..S[99]. Sell all of B -> C. The after portfolio
    # holds only A and C, but B is in the before portfolio, so both windows are those of
    # {A, B, C}: risk S[21]..S[99] (79 returns), performance S[20]..S[99] (80 sessions).
    # (Over {A, C} alone they would be S[1]..S[99] (99) and S[0]..S[99] (100).)
    #   valuation: B 5 x 400 = 2000 -> C 2000/560 = 25/7 ; after A 5000 (5/7), C 2000 (2/7)
    # All tickers move together (rho = 1), so the portfolio moves +/-a with a = sum w_i a_i:
    #   before a = 5/7 x 1% + 2/7 x 0.5% = 0.06/7 = 0.857143% ;
    #   after  a = 5/7 x 1% + 2/7 x 2%   = 0.09/7 = 1.285714%
    #   vol = sqrt(252 x 80/79 x a^2) = 15.97466 x a:
    #   before 0.1369257, after 0.2053885 (over {A, C}'s 99 returns: 0.2051291, wrong)
    # RC with rho = 1 is w_i s_i / sum_j w_j s_j:
    #   before A (5/7 x 1) / (6/7) = 5/6, B (2/7 x 0.5) / (6/7) = 1/6
    #   after  A (5/7 x 1) / (9/7) = 5/9 = 0.5555556, C (2/7 x 2) / (9/7) = 4/9 = 0.4444444
    # Performance over S[20]..S[99] (40 ups, 39 downs, 113 days), a as above:
    #   total = (1 + a)^40 (1 - a)^39 - 1 ; max DD = ((1 + a)(1 - a))^39 / (1 + a) - 1
    #   before total 0.0056856, max DD -0.0113356, annualized 0.0184944
    #   after  total 0.0063478, max DD -0.0190391, annualized 0.0206637
    series = [make_series(A), make_series(B, first=20), make_series(C)]
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, fraction="1")], series)

    assert [p.ticker for p in result.after.positions] == [A, C]
    assert position(result.after, C).shares == Fraction(25, 7)
    assert result.risk_window == RiskWindow(S[21], S[99], 79)
    assert result.performance_window == PerformanceWindow(S[20], S[99], 80)
    for scenario in (result.before, result.after):
        assert scenario.performance.growth.index[0].date() == S[20]
        assert len(scenario.performance.growth) == 80
    assert codes(result) == [WINDOW_SHORTENED, WINDOW_SHORTENED]
    assert all(B in w.message for w in result.warnings)

    assert result.before.risk.volatility == pytest.approx(0.1369257, **HAND)
    assert result.after.risk.volatility == pytest.approx(0.2053885, **HAND)
    assert result.before.risk.risk_contributions == pytest.approx(
        {A: 0.8333333, B: 0.1666667}, **HAND
    )
    assert result.after.risk.risk_contributions == pytest.approx(
        {A: 0.5555556, C: 0.4444444}, **HAND
    )
    before, after = result.before.performance, result.after.performance
    assert before.total_return == pytest.approx(0.0056856, **HAND)
    assert before.max_drawdown == pytest.approx(-0.0113356, **HAND)
    assert before.annualized_return == pytest.approx(0.0184944, **HAND)
    assert after.total_return == pytest.approx(0.0063478, **HAND)
    assert after.max_drawdown == pytest.approx(-0.0190391, **HAND)
    assert after.annualized_return == pytest.approx(0.0206637, **HAND)


def test_a_ticker_sold_out_and_bought_back_returns_to_its_before_place():
    # Q6 (approved). Trade 1: sell all of B (5 x 400 = 2000) -> C: C bought 2000/560 = 25/7.
    # Trade 2: sell 1 C (560) -> B: B bought 560/400 = 7/5 = 1.4 ; C left 25/7 - 1 = 18/7.
    #   after: A 20 x 250 = 5000 (0.7142857), B 1.4 x 400 = 560 (0.08),
    #          C 18/7 x 560 = 1440 (0.2057143); 5000 + 560 + 1440 = 7000
    # B was held before, so it is listed before C (a new ticker): [A, B, C], not [A, C, B].
    result = run(
        hold(A="20", B="5"),
        [
            Trade(sell_ticker=B, buy_ticker=C, fraction="1"),
            Trade(sell_ticker=C, buy_ticker=B, shares="1"),
        ],
    )
    assert [p.ticker for p in result.after.positions] == [A, B, C]
    assert position(result.after, B).shares == Fraction(7, 5)
    assert position(result.after, C).shares == Fraction(18, 7)
    assert weights_of(result.after) == pytest.approx({A: 0.7142857, B: 0.08, C: 0.2057143}, **HAND)
    assert result.after.total_value == pytest.approx(7000.0, **HAND)


def test_selling_exactly_all_shares_by_count_is_valid():
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, shares="5")])
    assert [p.ticker for p in result.after.positions] == [A, C]


def test_selling_exactly_the_full_value_in_dollars_is_valid():
    # B is worth exactly 5 x 400 = 2000, so $2,000 sells 2000/400 = 5 shares: all of it.
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, dollars="2000")])
    assert result.trades[0].shares_sold == Fraction(5)
    assert [p.ticker for p in result.after.positions] == [A, C]


def test_selling_more_shares_than_held_is_an_error():
    with pytest.raises(InvalidAmount, match=re.escape(B)) as raised:
        run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, shares="5.000001")])
    assert raised.value.code == INVALID_AMOUNT


def test_selling_more_dollars_than_the_position_is_worth_is_an_error():
    # B is worth 2000; $2,000.01 would be 5.000025 shares.
    with pytest.raises(InvalidAmount, match=re.escape(B)):
        run(hold(A="20", B="5"), [Trade(sell_ticker=B, buy_ticker=C, dollars="2000.01")])


def test_an_oversell_spread_across_two_trades_is_an_error():
    # 3 + 3 = 6 shares of B, but only 5 are held. Each trade alone would be valid.
    trades = [
        Trade(sell_ticker=B, buy_ticker=A, shares="3"),
        Trade(sell_ticker=B, buy_ticker=C, shares="3"),
    ]
    with pytest.raises(InvalidAmount, match=re.escape(B)):
        run(hold(A="20", B="5"), trades)


# --- NOT_HELD -----------------------------------------------------------------------------------


def test_selling_a_ticker_that_is_not_held_names_it_and_the_holdings():
    with pytest.raises(NotHeld) as raised:
        run(hold(A="20", B="5"), [Trade(sell_ticker=D, buy_ticker=A, shares="1")])
    assert raised.value.code == NOT_HELD
    message = str(raised.value)
    assert D in message and A in message and B in message


def test_selling_a_ticker_before_the_trade_that_buys_it_is_not_held():
    trades = [
        Trade(sell_ticker=C, buy_ticker=A, shares="1"),  # C is not held yet
        Trade(sell_ticker=A, buy_ticker=C, fraction="0.5"),
    ]
    with pytest.raises(NotHeld, match=re.escape(C)):
        run(hold(A="20", B="5"), trades)


def test_selling_a_ticker_again_after_selling_all_of_it_is_not_held():
    trades = [
        Trade(sell_ticker=B, buy_ticker=C, fraction="1"),
        Trade(sell_ticker=B, buy_ticker=A, fraction="0.5"),
    ]
    with pytest.raises(NotHeld, match=re.escape(B)):
        run(hold(A="20", B="5"), trades)


# --- original unchanged -------------------------------------------------------------------------


def test_the_saved_holdings_series_and_trades_are_not_modified():
    holdings = hold(A="20", B="5")
    series = standard_series(A, B, C, D)
    trades = [
        Trade(sell_ticker=A, buy_ticker=C, fraction="0.5"),
        Trade(sell_ticker=B, buy_ticker=C, fraction="1"),
    ]
    holdings_before = [h.model_dump() for h in holdings]
    frames_before = [s.to_frame() for s in series]
    trades_before = [t.model_dump() for t in trades]

    result = run(holdings, trades, series)

    assert len(holdings) == 2
    assert [h.model_dump() for h in holdings] == holdings_before  # A still 20, B still 5
    for s, frame in zip(series, frames_before, strict=True):
        pd.testing.assert_frame_equal(s.to_frame(), frame)
    assert [t.model_dump() for t in trades] == trades_before
    # The before scenario reports the saved holdings, and the after scenario differs from it.
    assert [(p.ticker, p.shares) for p in result.before.positions] == [
        (A, Fraction(20)),
        (B, Fraction(5)),
    ]
    assert [(p.ticker, p.shares) for p in result.after.positions] == [
        (A, Fraction(10)),
        (C, Fraction(125, 28) + Fraction(25, 7)),
    ]


# --- identical windows before and after: a shorter-history destination -------------------------


def late_destination():
    """A held (S[0]..S[99]); destination C lists late, at S[20]. 20 A at 250; sell 0.5 into C."""
    series = [make_series(A), make_series(C, first=20)]
    holdings = hold(A="20")
    trades = [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")]
    return holdings, trades, series


def test_a_shorter_history_destination_shortens_both_sides_windows():
    # align() over {A, C}: the coverage base is C's first bar S[20], so the risk window is the
    # returns on S[21]..S[99] = 79 observations. The performance window is S[20]..S[99], 80
    # sessions.
    # A alone would have had S[1]..S[99] (99 returns) and S[0]..S[99]: the before side must NOT.
    holdings, trades, series = late_destination()
    result = run(holdings, trades, series)
    assert result.risk_window == RiskWindow(S[21], S[99], 79)
    assert result.performance_window == PerformanceWindow(S[20], S[99], 80)
    for scenario in (result.before, result.after):
        assert scenario.performance.growth.index[0].date() == S[20]
        assert scenario.performance.growth.index[-1].date() == S[99]
        assert len(scenario.performance.growth) == 80
    # align() and performance_window() each explain the late start; both are passed through.
    assert codes(result) == [WINDOW_SHORTENED, WINDOW_SHORTENED]
    assert all(C in w.message for w in result.warnings)


def test_the_before_side_risk_uses_the_shortened_window_by_hand():
    # Before = A only (weight 1). Returns on k = 21..99: odd k +1% (21, 23, .., 99: 40 of them),
    # even k -1% (22, .., 98: 39). n = 79, var = (n + 1) a^2 / n = 80/79 x 1e-4 = 1.0126582e-4
    #   vol_before = sqrt(252 x 1.0126582e-4) = sqrt(0.025518987) = 0.1597466
    #   (over A's own 99 returns it would be sqrt(252 x 100/99 x 1e-4) = 0.1595448)
    # After = 0.5 A + 0.5 C (2500 each): r_p = 0.5 x (+/-1%) + 0.5 x (+/-2%) = +/-1.5%, so
    #   vol_after = 1.5 x 0.1597466 = 0.2396200
    # RC after: s_A = s, s_C = 2s, rho = 1. (Sw)_A = 0.5 s^2 + 0.5 x 2s^2 = 1.5 s^2,
    #   (Sw)_C = 0.5 x 2s^2 + 0.5 x 4s^2 = 3 s^2, w'Sw = 0.5 x 1.5 + 0.5 x 3 = 2.25 s^2
    #   RC_A = 0.75 / 2.25 = 1/3 = 0.3333333, RC_C = 1.5 / 2.25 = 2/3 = 0.6666667
    holdings, trades, series = late_destination()
    result = run(holdings, trades, series)
    assert result.before.risk.volatility == pytest.approx(0.1597466, **HAND)
    assert result.before.risk.risk_contributions == pytest.approx({A: 1.0}, **HAND)
    assert result.after.risk.volatility == pytest.approx(0.2396200, **HAND)
    assert result.after.risk.risk_contributions == pytest.approx(
        {A: 0.3333333, C: 0.6666667}, **HAND
    )
    assert result.before.concentration.effective_positions == pytest.approx(1.0, **HAND)
    assert result.after.concentration.effective_positions == pytest.approx(2.0, **HAND)


def test_the_before_side_performance_uses_the_shortened_window_by_hand():
    # Window S[20]..S[99]: V_0 = 1 on S[20], then 79 returns starting with k = 21 (odd, up).
    # Before (A, +/-1%): 40 ups and 39 downs.
    #   V_T = 1.01^40 x 0.99^39 = 1.01 x 0.9999^39 = 1.0060685 ; total = 0.0060685
    #   (over S[0]..S[99] it would be 1.01 x 0.9999^49 - 1 = 0.0050629)
    #   Peak = 1.01 after the first return (each later up-day reaches 1.01 x 0.9999^j < 1.01).
    #   Trough = after the last down-day (k = 98): 0.9999^39.
    #   max DD = 0.9999^39 / 1.01 - 1 = -0.0137550
    #   calendar days = 2024-05-23 - 2024-01-31 = 113 ; annualized = 1.0060685^(365.25/113) - 1
    #                 = 0.0197483
    # After (+/-1.5%): V_T = 1.015 x 0.999775^39 ; total = 0.0061313
    #   max DD = 0.999775^39 / 1.015 - 1 = -0.0233868 ; annualized = 0.0199543
    holdings, trades, series = late_destination()
    result = run(holdings, trades, series)
    before, after = result.before.performance, result.after.performance
    assert before.total_return == pytest.approx(0.0060685, **HAND)
    assert before.max_drawdown == pytest.approx(-0.0137550, **HAND)
    assert before.annualized_return == pytest.approx(0.0197483, **HAND)
    assert after.total_return == pytest.approx(0.0061313, **HAND)
    assert after.max_drawdown == pytest.approx(-0.0233868, **HAND)
    assert after.annualized_return == pytest.approx(0.0199543, **HAND)


def test_both_sides_match_the_approved_functions_on_the_one_shared_alignment():
    # Identity check: before and after are what risk(), performance() and valuation() give on
    # ONE align() / performance_window() result over {A, C}.
    holdings, trades, series = late_destination()
    result = run(holdings, trades, series)
    alignment = align(series, S[0], S[99])
    perf = performance_window(series, S[0], S[99])

    expected_value = valuation(holdings, series, S[99])
    assert result.before.total_value == pytest.approx(expected_value.total_value, **IDENTITY)

    for scenario in (result.before, result.after):
        weights = weights_of(scenario)
        tickers = list(weights)
        expected_risk = risk(weights, alignment.returns[tickers])
        expected_perf = performance(weights, perf.window, perf.returns[tickers])
        assert scenario.risk.volatility == pytest.approx(expected_risk.volatility, **IDENTITY)
        assert scenario.performance.total_return == pytest.approx(
            expected_perf.total_return, **IDENTITY
        )
        assert scenario.performance.max_drawdown == pytest.approx(
            expected_perf.max_drawdown, **IDENTITY
        )


# --- identical windows: a gappier destination ---------------------------------------------------


def test_a_destination_with_an_internal_gap_gives_both_sides_the_same_subwindow():
    # C has no bar on S[30]. align() drops C's returns on S[30] and S[31] (into and out of the
    # gap) for every ticker: risk window S[1]..S[99] with 99 - 2 = 97 observations.
    # performance_window(): the latest continuous run is S[31]..S[99] = 69 sessions (>= 60).
    holdings = hold(A="20")
    series = [make_series(A), make_series(C, missing=(30,))]
    result = run(holdings, [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)
    assert result.risk_window == RiskWindow(S[1], S[99], 97)
    assert result.performance_window == PerformanceWindow(S[31], S[99], 69)
    # 2 of 99 candidate returns missing (2.02% > 2%) also gives DATA_QUALITY.
    assert codes(result) == [DROPPED_OBSERVATIONS, DATA_QUALITY, PERFORMANCE_SUBWINDOW]
    assert C in result.warnings[-1].message and str(S[30]) in result.warnings[-1].message

    # Before (A only) over 97 returns: k = 1..99 without 30 (down) and 31 (up): 49 up, 48 down.
    #   var = (n + 1) a^2 / n = 98/97 x 1e-4 ; vol = sqrt(252 x 98/97 x 1e-4) = 0.1595613
    #   (A's own 99 returns would give 0.1595448) ; after = 1.5 x 0.1595613 = 0.2393419
    assert result.before.risk.volatility == pytest.approx(0.1595613, **HAND)
    assert result.after.risk.volatility == pytest.approx(0.2393419, **HAND)

    # Before performance over S[31]..S[99]: 68 returns k = 32..99, starting with k = 32 (down);
    # 34 downs and 34 ups. V_T = 0.9999^34 ; total = -0.0033944.
    #   Peak = V_0 = 1 (every later value is below 1). Trough after the last down-day (k = 98):
    #   0.99 x 0.9999^33 ; max DD = 0.99 x 0.9999^33 - 1 = -0.0132618
    #   days = 2024-05-23 - 2024-02-15 = 98 ; annualized = 0.9999^34^(365.25/98) - 1 = -0.0125926
    # After (+/-1.5%): total = 0.999775^34 - 1 = -0.0076217 ;
    #   max DD = 0.985 x 0.999775^33 - 1 = -0.0222874 ; annualized = -0.0281124
    before, after = result.before.performance, result.after.performance
    assert before.growth.index[0].date() == S[31] == after.growth.index[0].date()
    assert before.total_return == pytest.approx(-0.0033944, **HAND)
    assert before.max_drawdown == pytest.approx(-0.0132618, **HAND)
    assert before.annualized_return == pytest.approx(-0.0125926, **HAND)
    assert after.total_return == pytest.approx(-0.0076217, **HAND)
    assert after.max_drawdown == pytest.approx(-0.0222874, **HAND)
    assert after.annualized_return == pytest.approx(-0.0281124, **HAND)


def test_a_gap_too_late_for_60_sessions_makes_performance_unavailable_on_both_sides():
    # C has no bar on S[60]: the continuous run is S[61]..S[99] = 39 sessions < 60. A alone has
    # a full history, but the before side must not report performance on different dates.
    # Risk is still reported: 99 - 2 = 97 returns, as in the previous test.
    holdings = hold(A="20")
    series = [make_series(A), make_series(C, missing=(60,))]
    result = run(holdings, [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)
    assert result.performance_window is None
    assert result.before.performance is None
    assert result.after.performance is None
    assert PERFORMANCE_UNAVAILABLE in codes(result)
    assert result.risk_window == RiskWindow(S[1], S[99], 97)
    assert result.before.risk.volatility == pytest.approx(0.1595613, **HAND)


def test_a_destination_with_too_little_history_is_insufficient_history():
    # C lists at S[50]: returns on S[51]..S[99] = 49 common observations < 60.
    series = [make_series(A), make_series(C, first=50)]
    with pytest.raises(InsufficientHistory):
        run(hold(A="20"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)


def test_series_for_tickers_in_neither_portfolio_do_not_affect_the_windows():
    # D (bars only on S[90]..S[99]) is neither held nor bought, so it is ignored: the windows
    # over {A, B, C} are S[1]..S[99] (99 returns) and S[0]..S[99] (100 sessions), with no warning.
    series = [make_series(A), make_series(B), make_series(C), make_series(D, first=90)]
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)
    assert result.risk_window == RiskWindow(S[1], S[99], 99)
    assert result.performance_window == PerformanceWindow(S[0], S[99], 100)
    assert result.warnings == ()


# --- assumptions and other inputs ---------------------------------------------------------------


def test_the_result_states_no_fees_taxes_or_slippage_and_the_valuation_session():
    result = run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")])
    assert result.assumptions == (
        "No fees, taxes or slippage are included.",
        "Both legs of every trade are valued at the raw close on 2024-05-23.",  # S[99]
    )


def test_an_empty_trade_list_is_refused():
    with pytest.raises(ValueError, match="at least one trade"):
        run(hold(A="20", B="5"), [])


def test_duplicate_series_tickers_are_refused():
    series = [make_series(A), make_series(B), make_series(C), make_series(C)]
    with pytest.raises(ValueError, match=re.escape(C)):
        run(hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")], series)


# --- Trade validation (copilot.domain) ----------------------------------------------------------


def test_a_trade_normalizes_tickers_and_keeps_its_decimal_amount():
    trade = Trade(sell_ticker=" aaa.demo ", buy_ticker="ccc.demo", fraction="0.5")
    assert (trade.sell_ticker, trade.buy_ticker) == (A, C)
    assert trade.fraction == Decimal("0.5")
    assert trade.shares is None and trade.dollars is None


def test_a_fraction_of_exactly_one_is_valid():
    assert Trade(sell_ticker=A, buy_ticker=C, fraction="1").fraction == Decimal("1")


@pytest.mark.parametrize(
    "amounts",
    [
        {},
        {"shares": "1", "fraction": "0.5"},
        {"shares": "1", "dollars": "100"},
        {"fraction": "0.5", "dollars": "100"},
    ],
    ids=["none", "shares+fraction", "shares+dollars", "fraction+dollars"],
)
def test_a_trade_needs_exactly_one_amount(amounts):
    with pytest.raises(ValidationError):
        Trade(sell_ticker=A, buy_ticker=C, **amounts)


@pytest.mark.parametrize(
    "amounts",
    [
        {"shares": "0"},
        {"shares": "-1"},
        {"fraction": "0"},
        {"fraction": "-0.5"},
        {"fraction": "1.000001"},
        {"dollars": "0"},
        {"dollars": "-10"},
        {"fraction": 0.5},  # a float
        {"shares": True},  # a bool
        {"dollars": Decimal("NaN")},
        {"shares": Decimal("Infinity")},
    ],
)
def test_an_invalid_amount_is_rejected(amounts):
    with pytest.raises(ValidationError):
        Trade(sell_ticker=A, buy_ticker=C, **amounts)


def test_a_trade_with_the_same_sell_and_buy_ticker_is_rejected():
    with pytest.raises(ValidationError):
        Trade(sell_ticker=A, buy_ticker=" aaa.demo", shares="1")


def test_a_trade_with_an_invalid_ticker_is_rejected():
    with pytest.raises(ValidationError):
        Trade(sell_ticker="1ABC", buy_ticker=C, shares="1")


# --- stage-2 regressions (approved R1-R11): extreme and unrepresentable amounts -----------------
#
# Approved decisions:
# D1 A trade whose accounting cannot be represented (its proceeds, or a value or weight of the
#    after positions it produces) raises InvalidAmount (INVALID_AMOUNT), naming the ticker and
#    saying "not representable". Errors of the before valuation, alignment, risk and performance
#    keep their own types.
# D2 InvalidAmount messages stay below 300 characters. A requested amount is shown as given when
#    its text has at most 40 characters, otherwise in bounded scientific notation marked
#    approximate; exact internal quantities always use that form. Nothing is formatted through
#    float(), and the calculation stays exact. No amount is capped.
#
# A `Trade` accepts any finite positive Decimal. An exact Fraction of
# Decimal("1e999999999999999999") or Decimal("1e-999999999999999999") needs 10**18 digits, so
# R1-R5 run in a SEPARATE PROCESS
# with a hard timeout: a regression fails in bounded time instead of hanging the suite.
# Holdings A 20 at 250 (5000), B 5 at 400 (2000); every trade sells A and buys C (560).
#   R1 shares 1e999999999999999999 > 20 held            -> InvalidAmount, A, "more than"
#   R2 dollars 1e999999999999999999 > 5000 of value     -> InvalidAmount, A, "more than"
#   R3 shares 1e-999999999999999999: proceeds 2.5e-999999999999999997 < 2^-1075 (2.47e-324)
#   R4 fraction 1e-999999999999999999: proceeds 5000 x 1e-999999999999999999 < 2^-1075
#   R5 dollars 1e-999999999999999999: proceeds below 2^-1075
#      R3-R5 -> InvalidAmount, A, "not representable"

EXTREME_TIMEOUT_SECONDS = 120  # a typical run takes a few seconds, mostly importing pandas

_EXTREME_SCRIPT = """
import json, sys
from datetime import date
from decimal import Decimal
import pandas as pd
from copilot.domain import Holding, Trade
from copilot.engine.reallocation import simulate
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))

def series(ticker, close, amp):
    adj, adjs = 100.0, []
    for k in range(100):
        if k:
            adj *= 1 + amp if k % 2 == 1 else 1 - amp
        adjs.append(adj)
    frame = pd.DataFrame(
        {"close": [close] * 100, "adj_close": adjs}, index=pd.DatetimeIndex(S[:100])
    )
    return PriceSeries(ticker, "synthetic-test", frame)

A, B, C = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO"
prices = [series(A, 250.0, 0.01), series(B, 400.0, 0.005), series(C, 560.0, 0.02)]
holdings = [Holding(ticker=A, shares="20"), Holding(ticker=B, shares="5")]
outcomes = {}
for case in json.loads(sys.argv[1]):
    trade = Trade(sell_ticker=A, buy_ticker=C, **{case["kind"]: Decimal(case["amount"])})
    try:
        simulate(holdings, [trade], prices, S[0], S[99], S[99])
        outcomes[case["id"]] = {"kind": "result"}
    except BaseException as error:
        outcomes[case["id"]] = {
            "kind": type(error).__name__,
            "code": getattr(error, "code", None),
            "message": str(error),
        }
print(json.dumps(outcomes))
"""

EXTREME_CASES = [
    {"id": "R1-shares-huge", "kind": "shares", "amount": "1e999999999999999999"},
    {"id": "R2-dollars-huge", "kind": "dollars", "amount": "1e999999999999999999"},
    {"id": "R3-shares-tiny", "kind": "shares", "amount": "1e-999999999999999999"},
    {"id": "R4-fraction-tiny", "kind": "fraction", "amount": "1e-999999999999999999"},
    {"id": "R5-dollars-tiny", "kind": "dollars", "amount": "1e-999999999999999999"},
]


@pytest.fixture(scope="module")
def extreme_outcomes():
    """Run every extreme case once in a child process; fail in bounded time if it hangs."""
    try:
        done = subprocess.run(
            [sys.executable, "-c", _EXTREME_SCRIPT, json.dumps(EXTREME_CASES)],
            capture_output=True,
            text=True,
            timeout=EXTREME_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"simulate did not finish within {EXTREME_TIMEOUT_SECONDS}s: not bounded")
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    ("case_id", "phrase"),
    [
        ("R1-shares-huge", "more than"),
        ("R2-dollars-huge", "more than"),
        ("R3-shares-tiny", "not representable"),
        ("R4-fraction-tiny", "not representable"),
        ("R5-dollars-tiny", "not representable"),
    ],
)
def test_extreme_amounts_are_invalid_amounts_in_bounded_time(extreme_outcomes, case_id, phrase):
    outcome = extreme_outcomes[case_id]
    assert outcome["kind"] == "InvalidAmount", outcome
    assert outcome["code"] == INVALID_AMOUNT
    assert A in outcome["message"]
    assert phrase in outcome["message"]
    assert len(outcome["message"]) < 300


def test_r6_proceeds_that_round_to_zero_are_an_invalid_amount():
    # Sell 1e-327 B: proceeds = 400 x 1e-327 = 4e-325 < 2^-1075 = 2.47e-324, so float64 gives 0.
    trade = Trade(sell_ticker=B, buy_ticker=C, shares=Decimal("1e-327"))
    with pytest.raises(InvalidAmount, match="not representable") as raised:
        run(hold(A="20", B="5"), [trade])
    assert B in str(raised.value)
    assert len(str(raised.value)) < 300


def test_r7_an_after_weight_that_rounds_to_zero_is_an_invalid_amount():
    # Sell 1e-326 B: proceeds 4e-324 round to the smallest float64 4.94e-324 (representable),
    # but C's after weight is 4e-324 / 7000 = 5.7e-328, which rounds to 0.
    trade = Trade(sell_ticker=B, buy_ticker=C, shares=Decimal("1e-326"))
    with pytest.raises(InvalidAmount, match="not representable") as raised:
        run(hold(A="20", B="5"), [trade])
    assert C in str(raised.value)
    assert len(str(raised.value)) < 300


def huge_position():
    """A holds 1e400 + 0.5 shares at a raw close of 1e-300 (value about 1e100); B holds 5."""
    holding = Holding(ticker=A, shares="1" + "0" * 400 + ".5")
    assert Fraction(holding.shares) == Fraction(2 * 10**400 + 1, 2)
    series = [make_series(A, close=1e-300), make_series(B)]
    return [holding, Holding(ticker=B, shares="5")], series


@pytest.mark.parametrize(
    "amount",
    [{"shares": Decimal("2e400")}, {"dollars": Decimal("2e100")}],
    ids=["R8a-shares", "R8b-dollars"],
)
def test_r8_overselling_a_position_beyond_float64_is_an_invalid_amount(amount):
    # 2e400 shares > 1e400 + 0.5 held ; $2e100 > the position's value of about 1e100.
    holdings, series = huge_position()
    with pytest.raises(InvalidAmount) as raised:
        run(holdings, [Trade(sell_ticker=A, buy_ticker=B, **amount)], series)
    assert A in str(raised.value)
    assert len(str(raised.value)) < 300


def test_r9_selling_half_of_a_position_beyond_float64_still_works():
    # sold = (2 x 10^400 + 1)/2 / 2 = (2 x 10^400 + 1)/4 exactly. A keeps half its value (about
    # 5e99) and B receives the other half; B's original 2000 is negligible, so both weigh 0.5.
    holdings, series = huge_position()
    result = run(holdings, [Trade(sell_ticker=A, buy_ticker=B, fraction="0.5")], series)
    assert result.trades[0].shares_sold == Fraction(2 * 10**400 + 1, 4)
    assert weights_of(result.after) == pytest.approx({A: 0.5, B: 0.5}, **HAND)
    assert result.after.total_value == pytest.approx(result.before.total_value, **IDENTITY)


def test_r10_a_tiny_representable_sale_still_works():
    # Sell 1e-300 A: proceeds 250 x 1e-300 = 2.5e-298 ; bought 2.5e-298 / 560 = 25/(56 x 10^300) ;
    # C's weight 2.5e-298 / 7000 = 3.5714286e-302 (a normal float64). Ratios are compared to 1,
    # because abs=1e-12 would make any comparison of numbers near 1e-298 pass.
    result = run(
        hold(A="20", B="5"), [Trade(sell_ticker=A, buy_ticker=C, shares=Decimal("1e-300"))]
    )
    trade = result.trades[0]
    assert trade.shares_sold == Fraction(1, 10**300)
    assert trade.shares_bought == Fraction(25, 56 * 10**300)
    assert trade.proceeds / 2.5e-298 == pytest.approx(1.0, **HAND)
    assert position(result.after, C).weight / 3.5714286e-302 == pytest.approx(1.0, **HAND)


def test_r11_a_400_digit_share_amount_is_an_invalid_amount_with_a_short_message():
    # 10^400 - 1 shares > 20 held. The amount's 400-digit text must not be copied into the message.
    trade = Trade(sell_ticker=A, buy_ticker=C, shares=Decimal("9" * 400))
    with pytest.raises(InvalidAmount) as raised:
        run(hold(A="20", B="5"), [trade])
    assert A in str(raised.value)
    assert "about 1.000000E+400" in str(raised.value)
    assert len(str(raised.value)) < 300


@pytest.mark.parametrize("kind", ["shares", "dollars"], ids=["R12-shares", "R13-dollars"])
def test_r12_r13_rounding_that_carries_past_decimals_maximum_exponent_is_an_invalid_amount(kind):
    # 9.99999995000000000000000000000E+999999999999999999 (51 characters, adjusted exponent =
    # Emax) is far more than the 20 shares or $5000 held. Shown at 7 significant digits it rounds
    # up to 1.000000E+1000000000000000000, one past Decimal's maximum exponent. That must not leak
    # a decimal.Overflow: it is an InvalidAmount whose message still fits the budget.
    amount = Decimal("9.99999995000000000000000000000E+999999999999999999")
    trade = Trade(sell_ticker=A, buy_ticker=C, **{kind: amount})
    with pytest.raises(InvalidAmount, match="more than") as raised:
        run(hold(A="20", B="5"), [trade])
    assert A in str(raised.value)
    assert "about 1.000000E+1000000000000000000" in str(raised.value)
    assert len(str(raised.value)) < 300


# --- Hypothesis: exact share accounting and value conservation ----------------------------------

TICKERS = [A, B, C, D]


@st.composite
def scenarios(draw):
    held = draw(st.lists(st.sampled_from(TICKERS), min_size=1, max_size=3, unique=True))
    # 0.000001 .. 10000 shares, at most 6 decimals.
    shares = {t: Decimal(draw(st.integers(1, 10**10))).scaleb(-6) for t in held}
    closes = {
        t: draw(st.floats(0.01, 10_000, allow_nan=False, allow_infinity=False)) for t in TICKERS
    }
    steps = draw(
        st.lists(
            st.tuples(
                st.integers(0, 2),  # which held ticker to sell
                st.integers(0, 2),  # which of the other three tickers to buy
                st.sampled_from(["shares", "fraction", "dollars"]),
                st.integers(1, 10_000),  # f = this / 10000, the share of the position to sell
            ),
            min_size=1,
            max_size=3,
        )
    )
    return shares, closes, steps


def floor_decimal(value: Fraction, places: int) -> Decimal:
    scale = 10**places
    return Decimal(math.floor(value * scale)) / Decimal(scale)


@settings(max_examples=60, deadline=None)
@given(scenarios())
def test_share_accounting_is_exact_and_value_is_conserved(scenario):
    shares, closes, steps = scenario
    price = {t: Fraction(closes[t]) for t in TICKERS}

    # Oracle: apply the trades with exact Fractions. Amounts are rounded DOWN, so never oversell.
    state = {t: Fraction(s) for t, s in shares.items()}
    held_now = list(shares)  # only used to pick a sell ticker that is held at that point
    first_bought = []  # tickers not held before, in the order each was first bought
    trades = []
    for sell_index, buy_index, kind, f in steps:
        sell = held_now[sell_index % len(held_now)]
        buy = [t for t in TICKERS if t != sell][buy_index]
        fraction = Fraction(f, 10_000)
        if kind == "fraction":
            amount = Decimal(f) / Decimal(10_000)
            sold = fraction * state[sell]
        elif kind == "shares":
            amount = floor_decimal(fraction * state[sell], 6)
            sold = Fraction(amount)
        else:
            amount = floor_decimal(fraction * state[sell] * price[sell], 2)
            sold = Fraction(amount) / price[sell]
        assume(amount > 0)
        trades.append(Trade(sell_ticker=sell, buy_ticker=buy, **{kind: amount}))
        state[sell] -= sold
        state[buy] = state.get(buy, Fraction(0)) + sold * price[sell] / price[buy]
        if buy not in held_now:
            held_now.append(buy)
        if buy not in shares and buy not in first_bought:
            first_bought.append(buy)
        if state[sell] == 0:
            del state[sell]
            held_now.remove(sell)

    # Q6 (approved): before order first, then new tickers by first purchase; sold out = absent.
    order = [t for t in shares if t in state] + [t for t in first_bought if t in state]
    holdings = [Holding(ticker=t, shares=s) for t, s in shares.items()]
    snapshot = [h.model_dump() for h in holdings]
    series = [make_series(t, close=closes[t]) for t in TICKERS]
    result = simulate(holdings, trades, series, S[0], S[99], S[99])

    assert [h.model_dump() for h in holdings] == snapshot
    assert [p.ticker for p in result.after.positions] == order
    total = sum((state[t] * price[t] for t in order), Fraction(0))
    for p in result.after.positions:
        assert p.shares == state[p.ticker]  # exact
        expected_weight = float(state[p.ticker] * price[p.ticker] / total)
        assert p.weight == pytest.approx(expected_weight, **IDENTITY)
    assert result.after.total_value == pytest.approx(result.before.total_value, **IDENTITY)
    assert math.fsum(weights_of(result.after).values()) == pytest.approx(1.0, **IDENTITY)
