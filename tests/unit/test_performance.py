"""Task 3.4 (stage 1): performance over the continuous performance window (PLAN section 6,
"Hypothetical return" and "Max drawdown" rows, data rules 1, 3 and 8).

Interface these tests encode (approved, Q1)
-------------------------------------------
    performance(weights, window, returns) -> Performance      # copilot.engine.performance

* `weights`: mapping ticker -> weight, one entry per column of `returns`, summing to 1.
* `window`: a `PerformanceWindow` from `performance_window()`; `window.start` is the base price
  session (V_0 = 1) and `window.end` is the last session.
* `returns`: one column per ticker, one row per session after the base through `window.end`
  (exactly the frame `performance_window()` returns).
* `Performance.growth`: pd.Series of V_0..V_T indexed by session date, V_0 = 1.0 at `window.start`.
  `total_return`, `annualized_return` and `max_drawdown` are floats.
* Input containing a gap raises ValueError. The ValueError names the first offending date, and
  the ticker when a value is NaN.

Approved decisions Q1-Q6 (user, Task 3.4 stage 1; recorded as recommended)
--------------------------------------------------------------------------
Q1 signature and return shape as above. Q2 calendar days = (window.end - window.start).days.
Q3 weight sum tolerance |sum(w) - 1| <= 1e-9 (absolute). Q4 zero weights are allowed. Q5 a growth
value that is not finite raises ValueError. Q6 the tests beyond the plan row (weight validation,
empty window, immutability, the +500% boundary, the non-finite input cases) are kept.

Error contract
--------------
Every refusal is a plain `ValueError` (no new exception type). `performance()` either returns
finite numbers or raises; it never returns inf, NaN or a partial result, and it never substitutes
a value. The message must contain the text shown, so the caller can tell the causes apart:

* Weights are checked first. A weight that is NaN or +/-inf: the ticker and "non-finite". A
  negative weight: the ticker and "negative" (holdings are long-only, so weights from
  `valuation()` are positive). Tickers that do not match the return columns exactly: the tickers.
  The sum must satisfy |sum(w) - 1| <= 1e-9 (absolute); otherwise the message contains "sum".
  Weights are used as given, not renormalized. A weight of exactly 0 is valid.
* Every return column is validated whatever its weight: a zero-weight ticker with a NaN or
  infinite return is still refused, because that return is bad input even though it would not
  change the result (and 0 * inf is NaN, which must never reach the growth path).
* A window with fewer than two sessions (no return observation) is refused.
* Dates are checked in this order: duplicate dates ("duplicate" and the date); a date outside
  base..end or the base itself (the date); a session with no row (the date).
* A NaN return: the ticker and the date (a gap). A +/-inf return: the ticker, the date and
  "non-finite". Returns come from consecutive-session prices, so inf appears when a valid price
  jumps by more than float64 can hold (1e-300 -> 1e100); `session_returns` and
  `performance_window` pass it through, so `performance()` is where it is refused.
* A growth value V_t that overflows float64: "growth" and the first date on which V_t is not
  finite. This is checked before annualization (two returns of 1e200 give V = 1e200 then 1e400).
* A growth value that falls below the smallest positive float64 (about 4.9e-324) is NOT an error
  and there is no underflow-rejection policy. Each reported value is the float64 nearest to the
  true running product: 0.0 only when float64 rounding produces zero (a positive subnormal stays
  positive). The running product keeps its scale underneath (normalized mantissa and integer
  exponent), so a trough below float64 does not by itself erase a later recovery; compounding the
  rounded floats would leave the growth at 0 for good. Recovery is not guaranteed exact in
  general (the mantissa is rounded each step); it is exact for the power-of-two regression below.
  Overflow stays an error, as above.
* A weight sum that overflows float64 (finite weights of 1e308 each) is refused with "sum".
* A window with no XNYS session in it (a weekend) claiming sessions is refused as an invalid
  window: the message contains "window" and both dates.
* A non-finite annualized return: "annualized return" in the message. A 1-day +600% gain
  (7 ** 365.25 ~ 4.6e308 > 1.8e308) and a 60-session window whose total return is 1e100 both
  overflow float64 when annualized. Windows of 60 or more sessions are NOT immune.
* The 60-session minimum stays with `performance_window()`; `performance()` does not enforce it.

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* Constant weights, rebalanced daily: r_p,t = sum_i w_i * r_i,t ; V_0 = 1 ; V_t = V_{t-1} *
  (1 + r_p,t) ; total = V_T - 1 ; max drawdown = min_t (V_t / max_{s<=t} V_s - 1) over the series
  INCLUDING V_0 ; annualized = (1 + total) ** (365.25 / calendar_days) - 1 where calendar_days =
  (window.end - window.start).days (base session to last session, not a session count).
* `S` is the list of XNYS sessions of 2024 (S[0] = Tue 2024-01-02). Price-path cases use one
  asset with weight 1, so the portfolio return is the asset's return, P_t / P_{t-1} - 1.
* Hand-computed examples use abs=1e-6, identities rel=1e-9 / abs=1e-12 (PLAN section 6, rule 8).
  No float is compared for exact equality.
"""

import math
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copilot.engine.alignment import PerformanceWindow, align, performance_window
from copilot.engine.performance import performance
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B = "AAA.DEMO", "BBB.DEMO"


def inputs(sessions, columns: dict[str, list[float]]):
    """Window = the given consecutive sessions; returns dated on every session after the first."""
    window = PerformanceWindow(sessions[0], sessions[-1], len(sessions))
    returns = pd.DataFrame(columns, index=pd.DatetimeIndex(sessions[1:]), dtype="float64")
    return window, returns


def prices_to_returns(prices: list[float]) -> list[float]:
    return [prices[i + 1] / prices[i] - 1.0 for i in range(len(prices) - 1)]


def run_single(prices: list[float]):
    """One asset, weight 1, on S[0..len(prices)-1], returns taken from the price path."""
    window, returns = inputs(S[: len(prices)], {A: prices_to_returns(prices)})
    return performance({A: 1.0}, window, returns)


def dates_of(series: pd.Series) -> list[date]:
    return [ts.date() for ts in series.index]


# --- max drawdown, from the plan's two examples ------------------------------------------------


def test_an_immediate_loss_is_a_drawdown_because_v0_is_in_the_series():
    # Prices [1.0, 0.9, 1.1] -> returns -0.1, 0.9->1.1 = +0.2222222.
    # V = [1.0, 0.9, 1.1]. Drawdown at V_1 = 0.9 / 1.0 - 1 = -0.10. Without V_0 the series would
    # be [0.9, 1.1] and the drawdown would be 0, so this is the V_0 test.
    result = run_single([1.0, 0.9, 1.1])
    assert result.max_drawdown == pytest.approx(-0.10, abs=1e-6)
    assert list(result.growth) == pytest.approx([1.0, 0.9, 1.1], abs=1e-6)
    assert result.total_return == pytest.approx(0.10, abs=1e-6)


def test_peak_to_trough_fall_is_measured_from_the_running_peak_not_from_the_start():
    # Prices [100, 120, 90, 130] -> returns +0.2, -0.25, +0.444444.
    # V = [1.0, 1.2, 0.9, 1.3]. Running peaks: 1.0, 1.2, 1.2, 1.3.
    # Drawdowns: 0, 0, 0.9 / 1.2 - 1 = -0.25, 0. Worst = -0.25. Total = 1.3 - 1 = 0.30.
    result = run_single([100.0, 120.0, 90.0, 130.0])
    assert result.max_drawdown == pytest.approx(-0.25, abs=1e-6)
    assert list(result.growth) == pytest.approx([1.0, 1.2, 0.9, 1.3], abs=1e-6)
    assert result.total_return == pytest.approx(0.30, abs=1e-6)


def test_a_path_that_only_rises_has_zero_drawdown():
    # Prices [100, 110, 121] -> returns +0.1, +0.1. V = [1.0, 1.1, 1.21]. Every V_t equals its
    # running peak, so every drawdown is 0. Total = 0.21.
    result = run_single([100.0, 110.0, 121.0])
    assert result.max_drawdown == pytest.approx(0.0, abs=1e-12)
    assert result.max_drawdown <= 0.0
    assert result.total_return == pytest.approx(0.21, abs=1e-6)


def test_the_deepest_of_several_drawdowns_wins_even_when_it_is_last_and_unrecovered():
    # Prices [100, 150, 120, 180, 108] -> returns +0.5, -0.2, +0.5, -0.4.
    # V = [1.0, 1.5, 1.2, 1.8, 1.08]. Running peaks: 1.0, 1.5, 1.5, 1.8, 1.8.
    # Drawdowns: 0, 0, 1.2 / 1.5 - 1 = -0.20, 0, 1.08 / 1.8 - 1 = -0.40. Worst = -0.40.
    # Total = 1.08 - 1 = 0.08 (positive total, yet the drawdown is -40%).
    result = run_single([100.0, 150.0, 120.0, 180.0, 108.0])
    assert result.max_drawdown == pytest.approx(-0.40, abs=1e-6)
    assert result.total_return == pytest.approx(0.08, abs=1e-6)


# --- the three-observation, two-asset example --------------------------------------------------

# Window S[2]..S[5] = Thu 2024-01-04 (base), Fri 01-05, Mon 01-08, Tue 01-09. Three return
# observations, dated 01-05, 01-08, 01-09. The weekend sits between 01-05 and 01-08.
THREE_OBS = {A: [0.10, -0.05, 0.02], B: [0.00, 0.05, -0.02]}
THREE_OBS_WINDOW = S[2:6]


def three_obs(weights):
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    return performance(weights, window, returns)


def test_three_observation_example_growth_total_and_drawdown():
    # Weights A 0.6, B 0.4.
    #   r_p1 = 0.6 * 0.10 + 0.4 * 0.00  = 0.060 + 0.000 = 0.060
    #   r_p2 = 0.6 * -0.05 + 0.4 * 0.05 = -0.030 + 0.020 = -0.010
    #   r_p3 = 0.6 * 0.02 + 0.4 * -0.02 = 0.012 - 0.008 = 0.004
    #   V_0 = 1;  V_1 = 1 * 1.06 = 1.06;  V_2 = 1.06 * 0.99 = 1.0494;
    #   V_3 = 1.0494 * 1.004 = 1.0535976
    #   total = 1.0535976 - 1 = 0.0535976
    #   running peaks 1, 1.06, 1.06, 1.06 -> drawdowns 0, 0, 1.0494 / 1.06 - 1 = -0.01,
    #   1.0535976 / 1.06 - 1 = -0.00604 -> worst = -0.01.
    result = three_obs({A: 0.6, B: 0.4})
    assert list(result.growth) == pytest.approx([1.0, 1.06, 1.0494, 1.0535976], abs=1e-6)
    assert dates_of(result.growth) == list(THREE_OBS_WINDOW)
    assert result.total_return == pytest.approx(0.0535976, abs=1e-6)
    assert result.max_drawdown == pytest.approx(-0.01, abs=1e-6)


def test_annualized_return_uses_calendar_days_from_base_to_end():
    # Base Thu 2024-01-04 to Tue 2024-01-09 = 5 calendar days (3 sessions of returns, so a
    # session count would give a different answer).
    #   exponent = 365.25 / 5 = 73.05
    #   ln(1.0535976) = 0.0522105935...      (total from the previous test)
    #   73.05 * 0.0522105935 = 3.81398386
    #   exp(3.81398386) = 45.33067058...  ->  annualized = 45.33067058 - 1 = 44.33067058
    result = three_obs({A: 0.6, B: 0.4})
    assert result.annualized_return == pytest.approx(44.33067058, abs=1e-6)


def test_weights_are_constant_each_day_not_buy_and_hold():
    # Buy and hold of the same 0.6 / 0.4 start would end at
    #   A: 1.10 * 0.95 * 1.02 = 1.0659 ; B: 1.00 * 1.05 * 0.98 = 1.029
    #   0.6 * 1.0659 + 0.4 * 1.029 = 0.63954 + 0.4116 = 1.05114 -> total 0.05114.
    # Daily rebalancing gives 0.0535976 (previous tests). The two differ by 0.0024, far outside
    # the 1e-6 tolerance, so this fails an implementation that lets the weights drift.
    result = three_obs({A: 0.6, B: 0.4})
    assert result.total_return == pytest.approx(0.0535976, abs=1e-6)
    assert abs(result.total_return - 0.05114) > 1e-3


def test_weights_are_matched_to_columns_by_ticker_not_by_position():
    # Same weights written in the opposite order must give the same answer. Swapping them
    # (A 0.4, B 0.6) is a different portfolio: r_p = 0.04, 0.01, -0.004 -> V_3 = 1.0461984,
    # total 0.0461984, drawdown -0.004, which must not be what we get.
    reordered = three_obs({B: 0.4, A: 0.6})
    assert reordered.total_return == pytest.approx(0.0535976, abs=1e-6)
    assert reordered.max_drawdown == pytest.approx(-0.01, abs=1e-6)
    swapped = three_obs({A: 0.4, B: 0.6})
    assert swapped.total_return == pytest.approx(0.0461984, abs=1e-6)
    assert swapped.max_drawdown == pytest.approx(-0.004, abs=1e-6)


# --- annualization ------------------------------------------------------------------------------


def one_year_window_with_one_move(move: float):
    """Window 2024-01-02 .. 2025-01-02: 253 sessions, 366 calendar days (2024 is a leap year).
    The only non-zero return is `move` on the second session; every other return is 0."""
    sessions = consecutive_sessions(date(2024, 1, 2), date(2025, 1, 2))
    assert (len(sessions), (sessions[-1] - sessions[0]).days) == (253, 366)
    returns = [0.0] * (len(sessions) - 1)
    returns[0] = move
    window, frame = inputs(sessions, {A: returns})
    return performance({A: 1.0}, window, frame)


def test_annualized_gain_over_366_calendar_days():
    # total = 0.10 (V_0 = 1, then x1.10, then flat).
    #   exponent = 365.25 / 366 = 0.99795082
    #   ln(1.10) = 0.09531018 ; 0.09531018 * 0.99795082 = 0.09511487
    #   exp(0.09511487) = 1.09978518 -> annualized = 0.09978518
    # A session-based exponent (365.25 / 252) would give 0.14813976 instead.
    result = one_year_window_with_one_move(0.10)
    assert result.total_return == pytest.approx(0.10, abs=1e-6)
    assert result.annualized_return == pytest.approx(0.09978518, abs=1e-6)
    assert result.max_drawdown == pytest.approx(0.0, abs=1e-12)


def test_annualized_loss_over_366_calendar_days():
    # total = -0.10 (V = 0.9 flat afterwards).
    #   ln(0.90) = -0.10536052 ; -0.10536052 * 0.99795082 = -0.10514461
    #   exp(-0.10514461) = 0.90019433 -> annualized = -0.09980567
    # Max drawdown = 0.9 / 1.0 - 1 = -0.10 (the immediate loss again).
    result = one_year_window_with_one_move(-0.10)
    assert result.total_return == pytest.approx(-0.10, abs=1e-6)
    assert result.annualized_return == pytest.approx(-0.09980567, abs=1e-6)
    assert result.max_drawdown == pytest.approx(-0.10, abs=1e-6)


def test_a_holiday_inside_the_window_is_not_a_gap():
    # Window Tue 2024-12-24 (base), Thu 12-26, Fri 12-27; Wed 12-25 is a market holiday, so the
    # returns are dated 12-26 and 12-27 and nothing is missing. Calendar days 12-24 -> 12-27 = 3.
    # Single asset, returns +0.001 then +0.002:
    #   V = [1, 1.001, 1.001 * 1.002 = 1.003002] ; total = 0.003002
    #   exponent = 365.25 / 3 = 121.75 ; ln(1.003002) = 0.00299750
    #   121.75 * 0.00299750 = 0.36494599 ; exp(0.36494599) = 1.44043621
    #   annualized = 0.44043621. (Treating the 2 sessions as 2 days would give 0.72878523.)
    sessions = consecutive_sessions(date(2024, 12, 24), date(2024, 12, 27))
    assert sessions == (date(2024, 12, 24), date(2024, 12, 26), date(2024, 12, 27))
    window, returns = inputs(sessions, {A: [0.001, 0.002]})
    result = performance({A: 1.0}, window, returns)
    assert list(result.growth) == pytest.approx([1.0, 1.001, 1.003002], abs=1e-6)
    assert result.total_return == pytest.approx(0.003002, abs=1e-6)
    assert result.annualized_return == pytest.approx(0.44043621, abs=1e-6)


# --- refuses input containing a gap -------------------------------------------------------------


def test_a_missing_return_is_refused_naming_the_ticker_and_date():
    # B has no return on Mon 2024-01-08 (a NaN). Compounding the other days would silently erase
    # that day's gain or loss.
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    returns.loc[pd.Timestamp("2024-01-08"), B] = float("nan")
    with pytest.raises(ValueError, match=r"BBB\.DEMO.*2024-01-08|2024-01-08.*BBB\.DEMO"):
        performance({A: 0.6, B: 0.4}, window, returns)


def test_a_missing_session_row_is_refused_naming_the_date():
    # The frame skips Mon 2024-01-08 entirely, as `align().returns` does when a ticker has a gap.
    # The window still claims 01-04..01-09, so the 01-08 row is missing, not zero.
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    returns = returns.drop(pd.Timestamp("2024-01-08"))
    with pytest.raises(ValueError, match="2024-01-08"):
        performance({A: 0.6, B: 0.4}, window, returns)


@pytest.mark.parametrize(
    ("extra_date", "label"),
    [
        (date(2024, 1, 4), "the base session itself"),
        (date(2024, 1, 3), "a session before the base"),
        (date(2024, 1, 10), "a session after the window end"),
    ],
)
def test_returns_outside_the_window_are_refused(extra_date, label):
    # A return on the base session, or outside base..end, means the frame and the window disagree
    # about which days are being compounded (`label` describes the case).
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    returns.loc[pd.Timestamp(extra_date)] = [0.01, 0.01]
    returns = returns.sort_index()
    with pytest.raises(ValueError, match=extra_date.isoformat()):
        performance({A: 0.6, B: 0.4}, window, returns)


def make_constant_series(ticker: str, rate: float, first: int, last: int, missing=()):
    """Bars on S[first..last] except `missing` positions; the price grows by `rate` per session."""
    price = 100.0
    dates, adj_close = [], []
    for k in range(first, last + 1):
        if k > first:
            price *= 1.0 + rate
        if k not in missing:
            dates.append(pd.Timestamp(S[k]))
            adj_close.append(price)
    frame = pd.DataFrame(
        {"close": [500.0 + i for i in range(len(dates))], "adj_close": adj_close},
        index=pd.DatetimeIndex(dates),
    )
    return PriceSeries(ticker, "synthetic-test", frame)


def test_a_real_internal_gap_is_refused_on_the_full_window_and_accepted_on_the_subwindow():
    # A returns +0.1% a session, B returns +0.2% a session, sessions S[0]..S[99]. B has no bar on
    # S[30] (2024-02-14), so B's returns dated S[30] and S[31] are dropped.
    # Weights 0.5 / 0.5 -> every portfolio return is 0.5 * 0.001 + 0.5 * 0.002 = 0.0015.
    series = [make_constant_series(A, 0.001, 0, 99), make_constant_series(B, 0.002, 0, 99, (30,))]
    start, end = S[0], S[99]
    weights = {A: 0.5, B: 0.5}

    # 1. The risk-window frame has 97 rows (99 candidates - 2 dropped), a hole at S[30], S[31].
    #    Feeding it as if it were continuous would compound 97 returns:
    #    1.0015 ** 97 - 1 = 0.15649165, which is wrong. It must be refused.
    risk = align(series, start, end)
    assert len(risk.returns) == 97
    full_window = PerformanceWindow(S[0], S[99], 100)
    with pytest.raises(ValueError, match="2024-02-14"):
        performance(weights, full_window, risk.returns)

    # 2. performance_window() returns the continuous subwindow S[31]..S[99] (69 sessions, 68
    #    returns, base 2024-02-15). Hand check:
    #      total = 1.0015 ** 68 - 1 = 0.10729884
    #      calendar days 2024-02-15 -> 2024-05-23 = 98 ; exponent = 365.25 / 98 = 3.72704082
    #      ln(1.0015) = 0.00149888 ; 68 * 0.00149888 = 0.10192358 (= ln of 1.10729884)
    #      annualized = exp(0.10192358 * 3.72704082) - 1 = exp(0.37989...) - 1 = 0.46209937
    result = performance_window(series, start, end)
    assert (result.window.start, result.window.end, result.window.sessions) == (S[31], S[99], 69)
    perf = performance(weights, result.window, result.returns)
    assert dates_of(perf.growth) == list(S[31:100])
    assert perf.total_return == pytest.approx(0.10729884, abs=1e-6)
    assert perf.annualized_return == pytest.approx(0.46209937, abs=1e-6)
    assert perf.max_drawdown == pytest.approx(0.0, abs=1e-12)


# --- other invalid input ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "weights",
    [
        {A: 0.6},  # B has no weight
        {A: 0.6, B: 0.3, "CCC.DEMO": 0.1},  # a weight for a ticker with no returns
        {A: 0.6, B: 0.3},  # sums to 0.9
        {A: 0.7, B: 0.4},  # sums to 1.1
    ],
)
def test_weights_must_match_the_columns_and_sum_to_one(weights):
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    with pytest.raises(ValueError):
        performance(weights, window, returns)


def test_a_window_with_no_returns_is_refused():
    # One session means zero calendar days and no return observation (annualizing divides by 0).
    window = PerformanceWindow(S[0], S[0], 1)
    returns = pd.DataFrame({A: []}, index=pd.DatetimeIndex([]), dtype="float64")
    with pytest.raises(ValueError):
        performance({A: 1.0}, window, returns)


def test_inputs_are_not_modified_and_results_do_not_alias_them():
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    weights = {A: 0.6, B: 0.4}
    returns_before = returns.copy(deep=True)
    result = performance(weights, window, returns)
    pd.testing.assert_frame_equal(returns, returns_before)
    assert weights == {A: 0.6, B: 0.4}
    result.growth.iloc[:] = 0.0  # mutating a result must not change later calls
    again = performance(weights, window, returns)
    assert list(again.growth) == pytest.approx([1.0, 1.06, 1.0494, 1.0535976], abs=1e-6)


# --- non-finite results and input ---------------------------------------------------------------


def contains_all(*parts: str) -> str:
    """A regex that matches when every part appears in the message, in any order."""
    return "".join(f"(?=.*{re.escape(part)})" for part in parts)


def make_price_series(ticker: str, prices: list[float]) -> PriceSeries:
    """Bars on S[0..len(prices)-1]; raw close equals adjusted close."""
    index = pd.DatetimeIndex(S[: len(prices)])
    return PriceSeries(
        ticker, "synthetic-test", pd.DataFrame({"close": prices, "adj_close": prices}, index=index)
    )


def test_a_one_day_600_percent_gain_overflows_annualization_and_is_refused():
    # Base Tue 2024-01-02 to Wed 2024-01-03 = 1 calendar day, one return of +6.0 (+600%).
    #   V = [1, 7] ; total = 6.0 (finite) ; exponent = 365.25 / 1 = 365.25
    #   log10(7) = 0.845098 ; 365.25 * 0.845098 = 308.672 -> 7 ** 365.25 = 10 ** 308.672
    #   = 4.7e308, which is above the float64 maximum 1.797e308. The annualized return does not
    #   exist as a float, so performance() must raise rather than return inf.
    window, returns = inputs(S[:2], {A: [6.0]})
    with pytest.raises(ValueError, match="annualized return"):
        performance({A: 1.0}, window, returns)


def test_a_one_day_500_percent_gain_is_not_refused_when_the_annualized_value_still_fits():
    # Boundary partner of the previous test: a return of +5.0 (+500%) in one day, so the value
    # grows six-fold. V = [1, 6], total = 5.0.
    #   log10(6) = 0.7781513 ; 365.25 * 0.7781513 = 284.2197 -> 6 ** 365.25 = 10 ** 284.2197
    #   = 1.6586097e284, which fits. annualized = 1.6586097e284 - 1. A guard that refuses
    #   "large" results instead of non-finite ones fails here.
    window, returns = inputs(S[:2], {A: [5.0]})
    result = performance({A: 1.0}, window, returns)
    assert result.total_return == pytest.approx(5.0, abs=1e-6)
    assert result.annualized_return == pytest.approx(1.6586097064925443e284, rel=1e-9)


def test_overflow_in_a_valid_60_session_window_is_refused_too():
    # Window 2024-01-02 .. 2024-03-27 is 60 sessions (the performance minimum) and 85 calendar
    # days. Prices [1, 1e100, 1e100, ...flat]: the only non-zero return is 1e100 / 1 - 1 =
    # 1e100 (the -1 is lost in float64), so V = [1, 1e100, 1e100, ...], total = 1e100, and the
    # max drawdown is 0. Everything is finite except the annualized value:
    #   exponent = 365.25 / 85 = 4.29706 ; (1e100) ** 4.29706 = 10 ** 429.706 > 1.8e308.
    series = [make_price_series(A, [1.0, 1e100] + [1e100] * 58)]
    result = performance_window(series, date(2024, 1, 2), date(2024, 3, 27))
    assert (result.window.start, result.window.end, result.window.sessions) == (S[0], S[59], 60)
    assert (S[59] - S[0]).days == 85
    assert np.isfinite(result.returns.to_numpy()).all()  # the input itself is valid
    with pytest.raises(ValueError, match="annualized return"):
        performance({A: 1.0}, result.window, result.returns)


def test_a_growth_value_that_overflows_float64_is_refused_naming_growth_and_the_date():
    # Window Tue 2024-01-02 (base), Wed 01-03, Thu 01-04; one asset, weight 1; returns 1e200
    # on 01-03 and 01-04. Every input is finite.
    #   V_0 = 1 ; V_1 = 1 * (1 + 1e200) = 1e200 (finite, the +1 is lost in float64)
    #   V_2 = 1e200 * (1 + 1e200) = 1e400, above the float64 maximum 1.797e308 -> inf.
    # The first non-finite growth value is dated 2024-01-04, so the error names that date.
    window, returns = inputs(S[:3], {A: [1e200, 1e200]})
    assert np.isfinite(returns.to_numpy()).all()
    with pytest.raises(ValueError, match=contains_all("growth", "2024-01-04")):
        performance({A: 1.0}, window, returns)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf")], ids=["+inf", "-inf"])
def test_an_infinite_return_is_refused_naming_the_ticker_and_date(bad):
    # B has an infinite return on Mon 2024-01-08. NaN is the gap case (tested above); inf is a
    # different fault, so the message must say "non-finite".
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    returns.loc[pd.Timestamp("2024-01-08"), B] = bad
    with pytest.raises(ValueError, match=contains_all("BBB.DEMO", "2024-01-08", "non-finite")):
        performance({A: 0.6, B: 0.4}, window, returns)


def test_prices_valid_one_by_one_whose_return_overflows_are_refused_as_non_finite():
    # Prices 1e-300 -> 1e100 are each finite and positive, so the PriceSeries is valid. The
    # return 1e100 / 1e-300 - 1 = 1e400 exceeds float64, so session_returns gives inf on
    # 2024-01-03 (the next 58 returns are 0). performance_window() passes it through without a
    # warning (it is a valid 60-session window), so performance() has to refuse it.
    series = [make_price_series(A, [1e-300, 1e100] + [1e100] * 58)]
    result = performance_window(series, date(2024, 1, 2), date(2024, 3, 27))
    assert result.window.sessions == 60
    assert math.isinf(result.returns.iloc[0, 0])  # the premise: inf reached this far
    with pytest.raises(ValueError, match=contains_all(A, "2024-01-03", "non-finite")):
        performance({A: 1.0}, result.window, result.returns)


# --- duplicate dates and bad weights --------------------------------------------------------------


@pytest.mark.parametrize(
    "dates",
    [
        ["2024-01-05", "2024-01-08", "2024-01-08", "2024-01-09"],  # every session plus a repeat
        ["2024-01-05", "2024-01-08", "2024-01-08"],  # right row count, 01-09 replaced by a repeat
    ],
    ids=["extra-repeat", "repeat-in-place-of-a-session"],
)
def test_a_duplicate_date_is_refused_before_missing_dates_are_considered(dates):
    # Two rows dated Mon 2024-01-08. Without this check a repeated day would be compounded twice
    # (or, with the right row count, hide a missing session). Duplicates are reported first,
    # even when a session is also missing.
    window = PerformanceWindow(S[2], S[5], 4)
    returns = pd.DataFrame(
        {A: [0.01] * len(dates), B: [0.02] * len(dates)}, index=pd.DatetimeIndex(dates)
    )
    with pytest.raises(ValueError, match=contains_all("duplicate", "2024-01-08")):
        performance({A: 0.6, B: 0.4}, window, returns)


@pytest.mark.parametrize(
    ("weights", "offender"),
    [
        ({A: 1.2, B: -0.2}, B),  # sums to 1, so only the sign check can catch it
        ({A: -0.5, B: 1.5}, A),
    ],
    ids=["negative-second", "negative-first"],
)
def test_a_negative_weight_is_refused_naming_the_ticker_even_when_the_sum_is_one(weights, offender):
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    with pytest.raises(ValueError, match=contains_all(offender, "negative")):
        performance(weights, window, returns)


@pytest.mark.parametrize(
    ("weights", "offender"),
    [
        ({A: float("nan"), B: 0.4}, A),
        ({A: 0.6, B: float("inf")}, B),
        ({A: float("-inf"), B: 0.4}, A),
    ],
    ids=["nan", "+inf", "-inf"],
)
def test_a_non_finite_weight_is_refused_naming_the_ticker(weights, offender):
    # -inf is both negative and non-finite; non-finite is reported first because a sign check on
    # NaN is meaningless.
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    with pytest.raises(ValueError, match=contains_all(offender, "non-finite")):
        performance(weights, window, returns)


def test_a_zero_weight_is_valid_and_leaves_the_other_asset_alone():
    # Three-observation fixture with weights A = 1, B = 0, so the portfolio is A alone:
    #   r_p = 1 * [0.10, -0.05, 0.02] + 0 * [0.00, 0.05, -0.02] = [0.10, -0.05, 0.02]
    #   V = [1, 1.10, 1.10 * 0.95 = 1.045, 1.045 * 1.02 = 1.0659]
    #   total = 1.0659 - 1 = 0.0659
    #   running peaks 1, 1.10, 1.10, 1.10 -> drawdowns 0, 0, 1.045 / 1.10 - 1 = -0.05,
    #   1.0659 / 1.10 - 1 = -0.0310 -> worst = -0.05.
    result = three_obs({A: 1.0, B: 0.0})
    assert list(result.growth) == pytest.approx([1.0, 1.1, 1.045, 1.0659], abs=1e-6)
    assert dates_of(result.growth) == list(THREE_OBS_WINDOW)
    assert result.total_return == pytest.approx(0.0659, abs=1e-6)
    assert result.max_drawdown == pytest.approx(-0.05, abs=1e-6)


@pytest.mark.parametrize(
    ("bad", "words"),
    [
        (float("nan"), ()),  # a gap: ticker and date
        (float("inf"), ("non-finite",)),
        (float("-inf"), ("non-finite",)),
    ],
    ids=["nan", "+inf", "-inf"],
)
def test_a_bad_return_is_refused_even_for_a_zero_weight_ticker(bad, words):
    # B has weight 0, so its return would not change the result (0 * x = 0 for finite x), but
    # 0 * inf and 0 * NaN are NaN. The bad value is still input the caller must hear about.
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    returns.loc[pd.Timestamp("2024-01-08"), B] = bad
    with pytest.raises(ValueError, match=contains_all(B, "2024-01-08", *words)):
        performance({A: 1.0, B: 0.0}, window, returns)


@pytest.mark.parametrize("offset", [5e-10, -5e-10], ids=["+5e-10", "-5e-10"])
def test_a_weight_sum_within_1e_9_of_one_is_accepted(offset):
    # |sum - 1| = 5e-10 <= 1e-9: float rounding in how weights were produced is not an error.
    result = three_obs({A: 0.6, B: 0.4 + offset})
    assert result.total_return == pytest.approx(0.0535976, abs=1e-6)


@pytest.mark.parametrize("offset", [2e-9, -2e-9], ids=["+2e-9", "-2e-9"])
def test_a_weight_sum_more_than_1e_9_from_one_is_refused(offset):
    # |sum - 1| = 2e-9 > 1e-9. The message says "sum".
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    with pytest.raises(ValueError, match="sum"):
        performance({A: 0.6, B: 0.4 + offset}, window, returns)


# --- regressions from the stage-2 review ----------------------------------------------------------


def test_growth_that_underflows_float64_still_recovers_exactly():
    # Base Wed 2019-01-02; 550 sessions of -75% (factor 0.25 = 2**-2) then 550 sessions of +300%
    # (factor 4.0 = 2**2), 1101 sessions, 1100 returns, one asset with weight 1.
    #   After k falls V_k = 2**(-2k); after 550 falls V_550 = 2**-1100 = 10**-331.13 = 7.4e-332.
    #   The smallest positive float64 is 2**-1074 = 4.9e-324, so V_550 is not representable
    #   (a plain running product of rounded floats hits 2**-1074 at k = 537, 0 at k = 538, and
    #   stays 0 for ever, so it would end at 0 instead of 1).
    #   After j rises V_(550+j) = 2**(-1100 + 2j). j = 550 gives 2**0 = 1. Spot values:
    #   V_10 = 2**-20 = 9.5367431640625e-07 ; V_1090 (j = 540) = 2**-20 again ; V_1099 (j = 549)
    #   = 2**-2 = 0.25 ; V_1100 = 1.
    #   total = 1 - 1 = 0 ; annualized = 1 ** (365.25 / days) - 1 = 0 whatever the day count.
    #   The deepest fall is V_550 / 1 - 1 = 2**-1100 - 1 = -1 to float64 precision.
    sessions = consecutive_sessions(date(2019, 1, 2), date(2023, 12, 31))[:1101]
    assert len(sessions) == 1101
    window, returns = inputs(sessions, {A: [-0.75] * 550 + [3.0] * 550})
    result = performance({A: 1.0}, window, returns)

    growth = result.growth
    assert dates_of(growth) == list(sessions)
    assert growth.iloc[0] == pytest.approx(1.0, abs=1e-12)
    assert growth.iloc[10] == pytest.approx(9.5367431640625e-07, rel=1e-9, abs=1e-12)
    assert growth.iloc[550] == pytest.approx(0.0, abs=1e-300)  # reported as 0.0, not rejected
    assert growth.iloc[1090] == pytest.approx(9.5367431640625e-07, rel=1e-9, abs=1e-12)
    assert growth.iloc[1099] == pytest.approx(0.25, rel=1e-9, abs=1e-12)
    assert growth.iloc[1100] == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert np.isfinite(growth.to_numpy()).all()
    assert (growth.to_numpy() >= 0.0).all()
    assert result.total_return == pytest.approx(0.0, abs=1e-12)
    assert result.annualized_return == pytest.approx(0.0, abs=1e-12)
    assert result.max_drawdown == pytest.approx(-1.0, abs=1e-12)


def test_finite_weights_whose_sum_overflows_float64_are_refused_naming_the_sum():
    # 1e308 + 1e308 = 2e308 is above the float64 maximum 1.797e308. Each weight is finite and
    # non-negative, so only the sum check can catch it, and it must raise ValueError (not leak an
    # OverflowError from the summation).
    window, returns = inputs(THREE_OBS_WINDOW, THREE_OBS)
    with pytest.raises(ValueError, match="sum"):
        performance({A: 1e308, B: 1e308}, window, returns)


def test_a_window_with_no_sessions_in_it_is_refused_as_an_invalid_window():
    # Sat 2024-01-06 .. Sun 2024-01-07 contains no XNYS session, yet claims two. The calendar
    # lookup is empty; that must become a ValueError about the window, not an IndexError.
    assert consecutive_sessions(date(2024, 1, 6), date(2024, 1, 7)) == ()
    window = PerformanceWindow(date(2024, 1, 6), date(2024, 1, 7), 2)
    returns = pd.DataFrame({A: [0.01]}, index=pd.DatetimeIndex(["2024-01-08"]))
    with pytest.raises(ValueError, match=contains_all("window", "2024-01-06", "2024-01-07")):
        performance({A: 1.0}, window, returns)


# --- invariants against an independent oracle ---------------------------------------------------


@settings(max_examples=200, deadline=None)
@given(
    data=st.data(),
    n=st.integers(min_value=1, max_value=30),
    k=st.integers(min_value=1, max_value=3),
)
def test_matches_an_independent_oracle_and_keeps_its_invariants(data, n, k):
    tickers = [f"T{i}.DEMO" for i in range(k)]
    raw = data.draw(st.lists(st.integers(min_value=1, max_value=10), min_size=k, max_size=k))
    weights = {t: r / sum(raw) for t, r in zip(tickers, raw, strict=True)}
    rets = {
        t: data.draw(
            st.lists(
                st.floats(min_value=-0.5, max_value=0.5, allow_nan=False),
                min_size=n,
                max_size=n,
            )
        )
        for t in tickers
    }
    window, frame = inputs(S[: n + 1], rets)
    result = performance(weights, window, frame)

    # Oracle: log-space growth and an O(n^2) search over every earlier peak.
    rp = [math.fsum(weights[t] * rets[t][i] for t in tickers) for i in range(n)]
    logv = [0.0]
    for r in rp:
        logv.append(logv[-1] + math.log1p(r))
    v = [math.exp(x) for x in logv]
    worst = min(v[t] / v[s] - 1.0 for t in range(n + 1) for s in range(t + 1))
    days = (S[n] - S[0]).days
    total = v[-1] - 1.0

    assert dates_of(result.growth) == list(S[: n + 1])
    assert result.growth.iloc[0] == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert list(result.growth) == pytest.approx(v, rel=1e-9, abs=1e-12)
    assert result.total_return == pytest.approx(total, rel=1e-9, abs=1e-12)
    assert result.total_return == pytest.approx(result.growth.iloc[-1] - 1.0, rel=1e-9, abs=1e-12)
    assert result.max_drawdown == pytest.approx(worst, rel=1e-9, abs=1e-12)
    assert -1.0 < result.max_drawdown <= 0.0
    assert result.annualized_return == pytest.approx(
        (1.0 + total) ** (365.25 / days) - 1.0, rel=1e-9, abs=1e-12
    )


@settings(max_examples=100, deadline=None)
@given(
    prices=st.lists(
        st.floats(min_value=50.0, max_value=200.0, allow_nan=False), min_size=2, max_size=30
    )
)
def test_a_single_asset_total_return_is_last_price_over_first_price_minus_one(prices):
    # Prices stay within a 4x range so annualizing stays finite here (4 ** 365.25 ~ 1e220).
    # Overflow is not excluded by window length; it is tested explicitly in the
    # "non-finite results and input" section.
    result = run_single(prices)
    assert result.total_return == pytest.approx(prices[-1] / prices[0] - 1.0, rel=1e-9, abs=1e-12)
