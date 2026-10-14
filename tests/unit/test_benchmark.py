"""Task 3.7 (stage 1): benchmark comparison, beta and correlation on identical dates (PLAN
section 6, "Benchmark comparison" row, the "Edge cases" table, data rules 2, 3, 5 and 8).

Interface these tests encode (proposed, Q1-Q2; awaiting approval)
-----------------------------------------------------------------
    compare(weights, benchmark, returns, performance) -> Comparison   # copilot.engine.benchmark

* `weights`: mapping ticker -> weight for the HOLDINGS only, summing to 1 (as in `risk()`).
* `benchmark`: the benchmark ticker. It may also be a holding, or not be held at all.
* `returns`: the risk-window frame `align()` returns (`Alignment.returns`), computed over the
  holdings AND the benchmark together: exactly one column per holding plus a benchmark column.
* `performance`: the `PerformanceResult` that `performance_window()` returned for the same series
  (the holdings and the benchmark together). `performance.window` is None when performance is
  unavailable.
* `Comparison.benchmark`: str.
* `Comparison.portfolio_volatility`, `.benchmark_volatility`: float, annualized, risk window.
* `Comparison.portfolio_performance`, `.benchmark_performance`: `Performance` (Task 3.4), computed
  over the performance window; both None exactly when `performance.window` is None.
* `Comparison.beta`, `.correlation`: float or None, risk window. Never NaN.
* `Comparison.warnings`: tuple of `EngineWarning`, at most one per code (see Q7 for which).
  `BENCHMARK_ZERO_VARIANCE` is exported by `copilot.engine.benchmark`; `ZERO_VARIANCE` and
  `UNDEFINED_CORRELATION` are the ones from `copilot.engine.risk`.

Proposed decisions (Q1-Q10; recorded as recommended, pending the user's approval)
---------------------------------------------------------------------------------
Q1 signature as above. `compare()` is a pure function on data that was already aligned, like
   `risk()` and `performance()`. "Identical dates" holds by construction: the portfolio and the
   benchmark are read from ONE frame (risk) and ONE window (performance). Aligning the holdings and
   the benchmark TOGETHER is the caller's job (Task 3.9). The alternative, `compare(series, start,
   end)` doing the alignment itself, is NOT encoded here.
Q2 "same metrics on the benchmark" means volatility, total return, annualized return and max
   drawdown (and the growth path) for BOTH sides, plus beta and correlation. Risk contribution and
   concentration do not apply to a single instrument. `compare()` reuses `risk()` and
   `performance()`, so the numbers are the ones those approved functions give.
Q3 beta = cov(r_p, r_b) / var(r_b) and correlation = cov / sqrt(var_p var_b), both over the RISK
   window rows, sample statistics (ddof=1 in cov and in both variances), r_p,t = sum_i w_i r_i,t.
Q4 a benchmark whose returns are all equal (zero variance, decided exactly, no tolerance, as in
   Task 3.5 Q3) gives beta None, correlation None and the warning BENCHMARK_ZERO_VARIANCE (a NEW
   code; the plan only says "a warning"; the message names the benchmark). Its volatility is 0 and
   its performance is still reported. That one warning explains the benchmark volatility of 0 and
   both null values, so UNDEFINED_CORRELATION is not added on top of it.
Q5 NOT IN THE PLAN, needs a decision: a portfolio with zero variance against a moving benchmark has
   cov(r_p, r_b) = 0 exactly, so beta is defined and equals 0.0. Its correlation is 0 / 0, so None.
   Two warnings explain the returned fields: ZERO_VARIANCE (the portfolio volatility is 0) and
   UNDEFINED_CORRELATION (the correlation is None; the message names "portfolio"). The
   alternative is beta None as well.
Q6 no tolerance band and no clamping: a benchmark with a tiny but nonzero variance still gives a
   beta (however large); negative betas stay negative; a correlation is whatever the arithmetic
   gives (the Hypothesis test allows 1e-12 of rounding beyond +/-1).
Q7 Warnings. Task 3.9 CANNOT recover a warning that `compare()` discards: the volatility and
   correlation conditions are detected inside it, and the caller never sees the internal `risk()`
   calls. So `compare()` reports every warning that explains a value it returns being 0 or None:
   * BENCHMARK_ZERO_VARIANCE: the benchmark volatility is 0 and beta and correlation are None (Q4).
   * ZERO_VARIANCE: the portfolio volatility is 0 (a constant portfolio; Q5 and the both-constant
     case).
   * UNDEFINED_CORRELATION naming the portfolio: the correlation is None only because the
     portfolio is constant while the benchmark moves (Q5).
   It does NOT repeat what the caller already holds and owns: the warnings of `align()` and
   `performance_window()` (WINDOW_SHORTENED, DROPPED_OBSERVATIONS, DATA_QUALITY,
   PERFORMANCE_SUBWINDOW, PERFORMANCE_UNAVAILABLE) travel with the `Alignment` and
   `PerformanceResult` objects the caller passed in. It does not report a constant HOLDING that
   leaves the portfolio moving, because no returned field is affected (Task 3.9 gets that from
   `risk()` on the holdings).
Q8 performance unavailable (`performance.window is None`) leaves both performance fields None and
   the risk-window numbers untouched. `compare()` adds no warning of its own for it: the caller
   owns PERFORMANCE_UNAVAILABLE (see Q7).
Q9 weights are matched by ticker, not position, and column order does not matter (the benchmark
   column may come first or last); a weight of 0 is valid, as in Tasks 3.4-3.5.
Q10 the tests beyond the plan rows (validation, orthogonal benchmark, zero-weight holding,
   immutability, the Hypothesis oracle, the align()/performance_window() round trip) are kept.

Error contract (proposed)
-------------------------
Every refusal is a plain `ValueError`; `compare()` returns finite numbers or None, never inf or
NaN. Each test below injects ONE defect, so only the first check is order-sensitive:
1. The benchmark has no column in `returns`: the message contains "benchmark" and the ticker.
2. The columns of `returns` are not exactly the holdings plus the benchmark: the message names the
   unmatched tickers (a column nobody holds, or a holding with no returns).
3. Weights, rows, dates and values are validated exactly as `risk()` does (Task 3.5 contract):
   non-finite weight (ticker, "non-finite"), negative weight (ticker, "negative"), weight sum
   ("sum"), fewer than two rows ("at least two"), duplicate date ("duplicate" and the date), NaN
   (ticker, date, "gap"), +/-inf (ticker, date, "non-finite"). NaN is never dropped pairwise.
4. When `performance.window` is not None: the performance returns lack the benchmark column
   ("benchmark" and the ticker), or are not exactly one row per session after the base (the date
   named), as in `performance()` (Task 3.4 contract).

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* Sample statistics with n observations: cov(x, y) = sum_t (x_t - mean_x)(y_t - mean_y) / (n - 1),
  beta = cov(r_p, r_b) / var(r_b), rho = cov / sqrt(var_p x var_b), volatility = sqrt(252 x var).
* Most hand cases use 4 observations built from three zero-mean, mutually orthogonal patterns
  (the ones Task 3.5 uses):
      u = [+1, +1, -1, -1]   v = [+1, -1, +1, -1]   z = [+1, -1, -1, +1]
  Each has sum of squares 4. For X = sum_k a_k p_k and Y = sum_k b_k p_k over these patterns,
  cov(X, Y) = (sum_k a_k b_k) x 4/3 and var(X) = (sum_k a_k^2) x 4/3, so the 4/3 cancels in beta
  and in rho: beta = (sum a_k b_k) / (sum b_k^2) and
  rho = (sum a_k b_k) / sqrt(sum a_k^2 x sum b_k^2).
* `S` is the list of XNYS sessions of 2024 (S[0] = Tue 2024-01-02, S[5] = Tue 2024-01-09).
* Hand-computed examples use abs=1e-6, identities rel=1e-9 / abs=1e-12 (PLAN section 6, rule 8).
  No float is compared for exact equality.
"""

import math
import re
from datetime import date
from fractions import Fraction

import pandas as pd
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from copilot.engine.alignment import (
    PERFORMANCE_UNAVAILABLE,
    EngineWarning,
    PerformanceResult,
    PerformanceWindow,
    align,
    performance_window,
)
from copilot.engine.benchmark import BENCHMARK_ZERO_VARIANCE, compare
from copilot.engine.risk import UNDEFINED_CORRELATION, ZERO_VARIANCE
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO"
M = "MKT.DEMO"  # the benchmark

U = [1.0, 1.0, -1.0, -1.0]
V = [1.0, -1.0, 1.0, -1.0]
Z = [1.0, -1.0, -1.0, 1.0]

NO_PERFORMANCE = PerformanceResult(None, None, ())


def scaled(a: float, pattern: list[float]) -> list[float]:
    return [a * x for x in pattern]


def combo(*terms: tuple[float, list[float]]) -> list[float]:
    """sum_k a_k p_k for (a_k, p_k) terms, element by element."""
    return [sum(a * p[t] for a, p in terms) for t in range(len(terms[0][1]))]


def frame(columns: dict[str, list[float]], start: int = 1) -> pd.DataFrame:
    """Returns dated on consecutive 2024 sessions S[start], S[start + 1], ..."""
    n = len(next(iter(columns.values())))
    return pd.DataFrame(columns, index=pd.DatetimeIndex(S[start : start + n]), dtype="float64")


def perf_inputs(sessions, columns: dict[str, list[float]]) -> PerformanceResult:
    """Window = the given consecutive sessions; returns dated on every session after the first."""
    window = PerformanceWindow(sessions[0], sessions[-1], len(sessions))
    returns = pd.DataFrame(columns, index=pd.DatetimeIndex(sessions[1:]), dtype="float64")
    return PerformanceResult(window, returns, ())


def warning_codes(result) -> list[str]:
    return [w.code for w in result.warnings]


def warning(result, code):
    matches = [w for w in result.warnings if w.code == code]
    assert len(matches) == 1, f"expected exactly one {code} warning, got {result.warnings}"
    return matches[0]


def dates_of(series: pd.Series) -> list[date]:
    return [ts.date() for ts in series.index]


def assert_finite_or_none(result) -> None:
    """No NaN or inf leaves compare(): null values are None."""
    for value in (
        result.beta,
        result.correlation,
        result.portfolio_volatility,
        result.benchmark_volatility,
    ):
        assert value is None or math.isfinite(value)


# --- hand-computed beta, correlation and volatility ---------------------------------------------


def test_a_benchmark_that_is_not_held_gives_beta_correlation_and_both_volatilities():
    # A = 0.02u + 0.01v, C = 0.01u - 0.02z, weights 0.6 / 0.4. Benchmark M = 0.01u (not held).
    #   r_p = 0.6 A + 0.4 C = (0.012 + 0.004) u + 0.006 v - 0.008 z = 0.016u + 0.006v - 0.008z
    #   var_p = (0.016^2 + 0.006^2 + 0.008^2) x 4/3 = (2.56e-4 + 0.36e-4 + 0.64e-4) x 4/3
    #         = 3.56e-4 x 4/3 ;  var_M = 1e-4 x 4/3 ;  cov = 0.016 x 0.01 x 4/3 = 1.6e-4 x 4/3
    #   beta = 1.6e-4 / 1e-4 = 1.6   (the inverse, var_p / cov, would give 0.625)
    #   rho  = 1.6e-4 / sqrt(3.56e-4 x 1e-4) = 1.6e-4 / 1.8867963e-4 = 0.8479983
    #   vol_p = sqrt(252 x 3.56e-4 x 4/3) = sqrt(0.119616) = 0.3458555
    #   vol_M = sqrt(252 x 1e-4 x 4/3)    = sqrt(0.0336)   = 0.1833030
    # M is not a holding, so the weights over [A, C] are not diluted by the benchmark column.
    a = combo((0.02, U), (0.01, V))
    c = combo((0.01, U), (-0.02, Z))
    result = compare({A: 0.6, C: 0.4}, M, frame({A: a, C: c, M: scaled(0.01, U)}), NO_PERFORMANCE)
    assert result.benchmark == M
    assert result.beta == pytest.approx(1.6, abs=1e-6)
    assert result.correlation == pytest.approx(0.8479983, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.3458555, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.warnings == ()
    assert_finite_or_none(result)


def test_a_held_benchmark_is_one_of_the_holdings():
    # M = 0.01u and A = 0.01v, both held at 0.5 (columns [M, A]; the benchmark is the first column).
    #   r_p = 0.005u + 0.005v ; var_p = (2.5e-5 + 2.5e-5) x 4/3 = 5e-5 x 4/3
    #   var_M = 1e-4 x 4/3 ; cov = 0.005 x 0.01 x 4/3 = 5e-5 x 4/3
    #   beta = 5e-5 / 1e-4 = 0.5 ; rho = 5e-5 / sqrt(5e-5 x 1e-4) = 5e-5 / 7.0710678e-5 = 0.7071068
    #   vol_p = sqrt(252 x 5e-5 x 4/3) = sqrt(0.0168) = 0.1296148
    result = compare(
        {M: 0.5, A: 0.5},
        M,
        frame({M: scaled(0.01, U), A: scaled(0.01, V)}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(0.5, abs=1e-6)
    assert result.correlation == pytest.approx(0.7071068, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.1296148, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.warnings == ()


def test_a_negative_beta_is_reported_negative():
    # Holding A = -0.02u + 0.01v at weight 1, benchmark M = 0.01u.
    #   var_A = (4e-4 + 1e-4) x 4/3 = 5e-4 x 4/3 ; cov = -0.02 x 0.01 x 4/3 = -2e-4 x 4/3
    #   beta = -2e-4 / 1e-4 = -2
    #   rho  = -2e-4 / sqrt(5e-4 x 1e-4) = -2e-4 / 2.236068e-4 = -0.8944272
    #   vol_p = sqrt(252 x 5e-4 x 4/3) = sqrt(0.168) = 0.4098780
    result = compare(
        {A: 1.0}, M, frame({A: combo((-0.02, U), (0.01, V)), M: scaled(0.01, U)}), NO_PERFORMANCE
    )
    assert result.beta == pytest.approx(-2.0, abs=1e-6)
    assert result.beta < 0.0
    assert result.correlation == pytest.approx(-0.8944272, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.4098780, abs=1e-6)
    assert result.warnings == ()


def test_beta_divides_by_the_benchmark_variance_and_uses_ddof_1_around_nonzero_means():
    # A = [0.01, 0.03, 0.02] (mean 0.02, deviations [-0.01, +0.01, 0]),
    # B = [0.02, 0.00, 0.04] (mean 0.02, deviations [0, -0.02, +0.02]). n - 1 = 2:
    #   var_A = (1e-4 + 1e-4 + 0) / 2 = 1e-4 ; var_B = (0 + 4e-4 + 4e-4) / 2 = 4e-4
    #   cov   = ((-0.01)(0) + (0.01)(-0.02) + (0)(0.02)) / 2 = -1e-4
    #   rho   = -1e-4 / (0.01 x 0.02) = -0.5 in both directions
    # Portfolio A against benchmark B: beta = cov / var_B = -1e-4 / 4e-4 = -0.25.
    # Portfolio B against benchmark A: beta = cov / var_A = -1e-4 / 1e-4 = -1.0.
    # (Dividing by the portfolio variance instead would swap the two answers. ddof=0 in the
    #  variance only would give -1e-4 / 2.667e-4 = -0.375 and -1e-4 / 0.667e-4 = -1.5.)
    # Volatilities: sqrt(252 x 1e-4) = 0.1587451 for A ; sqrt(252 x 4e-4) = 0.3174902 for B.
    data = {A: [0.01, 0.03, 0.02], B: [0.02, 0.00, 0.04]}
    a_vs_b = compare({A: 1.0}, B, frame(data), NO_PERFORMANCE)
    assert a_vs_b.beta == pytest.approx(-0.25, abs=1e-6)
    assert a_vs_b.correlation == pytest.approx(-0.5, abs=1e-6)
    assert a_vs_b.portfolio_volatility == pytest.approx(0.1587451, abs=1e-6)
    assert a_vs_b.benchmark_volatility == pytest.approx(0.3174902, abs=1e-6)

    b_vs_a = compare({B: 1.0}, A, frame(data), NO_PERFORMANCE)
    assert b_vs_a.beta == pytest.approx(-1.0, abs=1e-6)
    assert b_vs_a.correlation == pytest.approx(-0.5, abs=1e-6)
    assert b_vs_a.portfolio_volatility == pytest.approx(0.3174902, abs=1e-6)
    assert b_vs_a.benchmark_volatility == pytest.approx(0.1587451, abs=1e-6)


def test_beta_and_correlation_use_the_whole_risk_window_but_performance_uses_its_own_window():
    # Risk window: 4 return dates S[1]..S[4]. Holding A = 0.02u + 0.01v = [0.03, 0.01, -0.01, -0.03]
    # at weight 1, benchmark M = 0.01u = [0.01, 0.01, -0.01, -0.01].
    #   beta = (0.02 x 0.01) / 0.01^2 = 2 ; rho = 2e-4 / sqrt(5e-4 x 1e-4) = 0.8944272
    #   vol_A = 0.4098780 ; vol_M = 0.1833030 (as above).
    # Performance window S[2]..S[4] (base S[2], returns on S[3] and S[4] only):
    #   A: -0.01, -0.03 -> V = [1, 0.99, 0.99 x 0.97 = 0.9603] ; total = -0.0397 ;
    #      peak stays 1 so max drawdown = 0.9603 / 1 - 1 = -0.0397
    #   M: -0.01, -0.01 -> V = [1, 0.99, 0.9801]             ; total = -0.0199 ; drawdown -0.0199
    # Using the 4 risk rows for performance would compound 4 returns; using only the 2 window rows
    # for beta would give a different beta (the window rows alone are -0.01/-0.01 and -0.03/-0.01).
    a = combo((0.02, U), (0.01, V))
    m = scaled(0.01, U)
    result = compare({A: 1.0}, M, frame({A: a, M: m}), perf_inputs(S[2:5], {A: a[2:], M: m[2:]}))
    assert result.beta == pytest.approx(2.0, abs=1e-6)
    assert result.correlation == pytest.approx(0.8944272, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.4098780, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert list(result.portfolio_performance.growth) == pytest.approx([1.0, 0.99, 0.9603], abs=1e-6)
    assert list(result.benchmark_performance.growth) == pytest.approx([1.0, 0.99, 0.9801], abs=1e-6)
    assert result.portfolio_performance.total_return == pytest.approx(-0.0397, abs=1e-6)
    assert result.portfolio_performance.max_drawdown == pytest.approx(-0.0397, abs=1e-6)
    assert result.benchmark_performance.total_return == pytest.approx(-0.0199, abs=1e-6)
    assert result.benchmark_performance.max_drawdown == pytest.approx(-0.0199, abs=1e-6)
    assert dates_of(result.portfolio_performance.growth) == list(S[2:5])


def test_a_tiny_but_nonzero_benchmark_variance_still_gives_a_beta():
    # No tolerance band (Q6). Holding A = 0.02u at weight 1, benchmark M = 1e-6 u.
    #   cov = 0.02 x 1e-6 x 4/3 ; var_M = (1e-6)^2 x 4/3
    #   beta = 0.02 / 1e-6 = 20000 ; rho = 1 (the same pattern).
    #   vol_p = 0.02 x sqrt(4/3) x sqrt(252) = 0.3666061 ;
    #   vol_M = 1e-6 x sqrt(4/3 x 252) = 1e-6 x 18.3303028 = 1.83303028e-5 (compared x 1e6).
    result = compare({A: 1.0}, M, frame({A: scaled(0.02, U), M: scaled(1e-6, U)}), NO_PERFORMANCE)
    assert result.beta == pytest.approx(20000.0, rel=1e-9)
    assert result.correlation == pytest.approx(1.0, abs=1e-9)
    assert result.portfolio_volatility == pytest.approx(0.3666061, abs=1e-6)
    assert result.benchmark_volatility * 1e6 == pytest.approx(18.3303028, abs=1e-6)
    assert result.warnings == ()


def test_an_uncorrelated_benchmark_gives_zero_beta_and_zero_correlation_not_none():
    # A = 0.01v, M = 0.01u: u . v = 0, so cov = 0 exactly and both variances are positive.
    # beta = 0 / var_M = 0 ; rho = 0 / (sqrt(var_A var_M)) = 0. A defined zero is 0.0, not None,
    # and raises no warning (None is reserved for "undefined").
    result = compare({A: 1.0}, M, frame({A: scaled(0.01, V), M: scaled(0.01, U)}), NO_PERFORMANCE)
    assert result.beta == pytest.approx(0.0, abs=1e-12)
    assert result.correlation == pytest.approx(0.0, abs=1e-12)
    assert result.beta is not None and result.correlation is not None
    assert result.warnings == ()


# --- the plan's check: beta of the benchmark against itself --------------------------------------

SELF = [0.02, -0.04, 0.03]  # nonzero mean (0.01 / 3), three observations


def test_the_benchmark_against_itself_has_beta_one_correlation_one_and_equal_metrics():
    # PLAN: beta of the benchmark versus itself = 1. Weights {M: 1.0}, benchmark M, returns
    # [0.02, -0.04, 0.03] on S[3]..S[5]; performance window S[2]..S[5] (base S[2]).
    #   cov(M, M) = var(M), so beta = 1 and rho = var / var = 1.
    #   mean = 0.01 / 3 ; deviations [0.016667, -0.043333, 0.026667] ;
    #   squares 2.7778e-4 + 18.7778e-4 + 7.1111e-4 = 28.6667e-4 ; var = 14.3333e-4 (n - 1 = 2)
    #   vol = sqrt(252 x 14.3333e-4) = sqrt(0.3612) = 0.6009992 on both sides.
    # Performance on both sides: V = [1, 1.02, 1.02 x 0.96 = 0.9792, 0.9792 x 1.03 = 1.008576] ;
    #   total = 0.008576 ; peaks 1, 1.02, 1.02, 1.02 -> drawdowns 0, 0, 0.9792/1.02 - 1 = -0.04,
    #   1.008576/1.02 - 1 = -0.0112 -> worst -0.04.
    #   annualized: 5 calendar days (S[2] 01-04 to S[5] 01-09), exponent 365.25 / 5 = 73.05 ;
    #   ln(1.008576) = 0.0085394 ; 73.05 x 0.0085394 = 0.6238057 ; exp = 1.8660161 -> 0.8660161.
    result = compare(
        {M: 1.0},
        M,
        frame({M: SELF}, start=3),
        perf_inputs(S[2:6], {M: SELF}),
    )
    assert result.beta == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.correlation == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.portfolio_volatility == pytest.approx(0.6009992, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.6009992, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(
        result.benchmark_volatility, rel=1e-9, abs=1e-12
    )
    for side in (result.portfolio_performance, result.benchmark_performance):
        assert list(side.growth) == pytest.approx([1.0, 1.02, 0.9792, 1.008576], abs=1e-6)
        assert side.total_return == pytest.approx(0.008576, abs=1e-6)
        assert side.max_drawdown == pytest.approx(-0.04, abs=1e-6)
        assert side.annualized_return == pytest.approx(0.8660161, abs=1e-6)
    assert result.warnings == ()


def test_a_zero_weight_holding_does_not_change_a_portfolio_that_is_the_benchmark():
    # Weights {M: 1.0, A: 0.0} with A moving (0.01v): r_p = r_M, so beta = 1 and rho = 1 as in the
    # self comparison, and A's returns play no part. (A weight of 0 is valid, Q9.)
    result = compare(
        {M: 1.0, A: 0.0},
        M,
        frame({M: scaled(0.01, U), A: scaled(0.01, V)}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.correlation == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.portfolio_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)


# --- side by side on identical dates: the three-observation example ------------------------------

THREE_OBS = {A: [0.10, -0.05, 0.02], B: [0.00, 0.05, -0.02]}  # the Task 3.4 example
MARKET = [0.02, -0.04, 0.03]  # the benchmark, on the same three dates


def test_side_by_side_three_observation_example_on_identical_dates():
    # Holdings A 0.6 / B 0.4 (Task 3.4's approved example), benchmark M = [0.02, -0.04, 0.03].
    # Return dates S[3], S[4], S[5]; performance window S[2]..S[5] (base S[2], 5 calendar days).
    # Portfolio (as in Task 3.4): r_p = [0.06, -0.01, 0.004] ; V = [1, 1.06, 1.0494, 1.0535976] ;
    #   total 0.0535976 ; drawdown 1.0494 / 1.06 - 1 = -0.01 ; annualized 44.33067058.
    # Benchmark: V = [1, 1.02, 0.9792, 1.008576] ; total 0.008576 ; drawdown -0.04 ; annualized
    #   0.8660161 (see the self comparison above).
    # Risk window, the same 3 dates (n - 1 = 2):
    #   r_p mean 0.054 / 3 = 0.018 ; deviations [0.042, -0.028, -0.014] ;
    #   var_p = (0.001764 + 0.000784 + 0.000196) / 2 = 0.001372 ; vol_p = sqrt(252 x 0.001372)
    #   = sqrt(0.345744) = 0.588 (exactly).
    #   M mean 0.01 / 3 ; deviations [0.016667, -0.043333, 0.026667] ; var_M = 0.0014333 ;
    #   vol_M = sqrt(0.3612) = 0.6009992.
    #   cov = (0.042 x 0.016667 + 0.028 x 0.043333 - 0.014 x 0.026667) / 2
    #       = (0.0007 + 0.00121333 - 0.00037333) / 2 = 0.00154 / 2 = 0.00077
    #   beta = 0.00077 / 0.0014333 = 0.5372093 ; rho = 0.00077 / sqrt(0.001372 x 0.0014333)
    #        = 0.00077 / 0.0014023 = 0.5490856.
    columns = {**THREE_OBS, M: MARKET}
    result = compare({A: 0.6, B: 0.4}, M, frame(columns, start=3), perf_inputs(S[2:6], columns))

    assert result.portfolio_volatility == pytest.approx(0.588, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.6009992, abs=1e-6)
    assert result.beta == pytest.approx(0.5372093, abs=1e-6)
    assert result.correlation == pytest.approx(0.5490856, abs=1e-6)

    p, b = result.portfolio_performance, result.benchmark_performance
    assert list(p.growth) == pytest.approx([1.0, 1.06, 1.0494, 1.0535976], abs=1e-6)
    assert p.total_return == pytest.approx(0.0535976, abs=1e-6)
    assert p.max_drawdown == pytest.approx(-0.01, abs=1e-6)
    assert p.annualized_return == pytest.approx(44.33067058, abs=1e-6)
    assert list(b.growth) == pytest.approx([1.0, 1.02, 0.9792, 1.008576], abs=1e-6)
    assert b.total_return == pytest.approx(0.008576, abs=1e-6)
    assert b.max_drawdown == pytest.approx(-0.04, abs=1e-6)
    assert b.annualized_return == pytest.approx(0.8660161, abs=1e-6)
    # Identical dates: both growth paths sit on the same sessions, base to last.
    assert dates_of(p.growth) == list(S[2:6])
    assert dates_of(b.growth) == list(S[2:6])
    assert result.warnings == ()


# --- edge case: a benchmark with zero variance ---------------------------------------------------


@pytest.mark.parametrize(
    "constant",
    [[0.0, 0.0, 0.0, 0.0], [0.003, 0.003, 0.003, 0.003]],
    ids=["all-zero", "constant-nonzero"],
)
def test_a_zero_variance_benchmark_has_null_beta_and_correlation_and_one_warning(constant):
    # PLAN edge case: benchmark with zero variance -> beta and correlation null with a warning.
    # Holding A = 0.01u (var 4e-4 / 3, vol 0.1833030), benchmark constant. beta would be
    # cov / 0 = 0 / 0, so nothing is divided. Zero variance is exact constancy (Q4). With four
    # observations numpy's naive variance of [0.003] * 4 happens to be exactly 0.0; the trap from
    # Task 3.5 (a tiny nonzero naive variance) is pinned by the three-observation test below.
    # Benchmark volatility is 0. The warning names the benchmark.
    result = compare({A: 1.0}, M, frame({A: scaled(0.01, U), M: constant}), NO_PERFORMANCE)
    assert result.beta is None
    assert result.correlation is None
    assert result.benchmark_volatility == pytest.approx(0.0, abs=1e-12)
    assert result.benchmark_volatility >= 0.0
    assert result.portfolio_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert warning_codes(result) == [BENCHMARK_ZERO_VARIANCE]
    assert M in warning(result, BENCHMARK_ZERO_VARIANCE).message
    assert_finite_or_none(result)


def test_a_constant_nonzero_benchmark_is_zero_variance_even_when_the_naive_variance_is_not():
    # The Task 3.5 trap, with three observations: np.var([0.003] * 3, ddof=1) = 2.8e-37 in float64
    # (the mean 0.009 / 3 rounds), whereas for four observations it is exactly 0.0. A test of
    # "computed variance == 0.0" would divide a real covariance by 2.8e-37 and report a huge beta.
    # Holding A = [0.01, -0.01, 0.0] (mean 0, var = (1e-4 + 1e-4 + 0) / 2 = 1e-4, vol =
    # sqrt(252 x 1e-4) = 0.1587451), benchmark [0.003] * 3: exact constancy, so beta and
    # correlation are None and the benchmark volatility is 0.
    result = compare(
        {A: 1.0}, M, frame({A: [0.01, -0.01, 0.0], M: [0.003, 0.003, 0.003]}), NO_PERFORMANCE
    )
    assert result.beta is None and result.correlation is None
    assert result.benchmark_volatility == pytest.approx(0.0, abs=1e-12)
    assert result.portfolio_volatility == pytest.approx(0.1587451, abs=1e-6)
    assert warning_codes(result) == [BENCHMARK_ZERO_VARIANCE]
    assert_finite_or_none(result)


def test_a_zero_variance_benchmark_still_reports_its_performance_beside_the_portfolios():
    # Plan: the benchmark's other metrics are unaffected. Holding A = [0.10, -0.05, 0.02] at weight
    # 1, benchmark M = [0, 0, 0], performance window S[2]..S[5] (5 calendar days).
    # Benchmark: V = [1, 1, 1, 1] ; total 0 ; drawdown 0 ; annualized 1 ** 73.05 - 1 = 0.
    # Portfolio: V = [1, 1.1, 1.1 x 0.95 = 1.045, 1.045 x 1.02 = 1.0659] ; total 0.0659 ;
    #   drawdown 1.045 / 1.1 - 1 = -0.05 ; annualized: ln(1.0659) = 0.0638195 ; x 73.05 = 4.662015 ;
    #   exp = 105.849196 -> 104.849196.
    columns = {A: [0.10, -0.05, 0.02], M: [0.0, 0.0, 0.0]}
    result = compare({A: 1.0}, M, frame(columns, start=3), perf_inputs(S[2:6], columns))
    assert result.beta is None and result.correlation is None
    assert warning_codes(result) == [BENCHMARK_ZERO_VARIANCE]
    b, p = result.benchmark_performance, result.portfolio_performance
    assert list(b.growth) == pytest.approx([1.0, 1.0, 1.0, 1.0], abs=1e-12)
    assert b.total_return == pytest.approx(0.0, abs=1e-12)
    assert b.max_drawdown == pytest.approx(0.0, abs=1e-12)
    assert b.annualized_return == pytest.approx(0.0, abs=1e-12)
    assert list(p.growth) == pytest.approx([1.0, 1.1, 1.045, 1.0659], abs=1e-6)
    assert p.total_return == pytest.approx(0.0659, abs=1e-6)
    assert p.max_drawdown == pytest.approx(-0.05, abs=1e-6)
    assert p.annualized_return == pytest.approx(104.849196, abs=1e-6)


def test_a_zero_variance_benchmark_and_portfolio_keep_the_warning_for_each_zero_volatility():
    # Q4 and Q7: both series are constant (all returns zero). Beta and correlation are None and
    # both volatilities are 0. BENCHMARK_ZERO_VARIANCE explains the benchmark volatility and both
    # nulls; ZERO_VARIANCE explains the portfolio volatility of 0 (Task 3.9 cannot recover it).
    # UNDEFINED_CORRELATION is not added: the benchmark warning already explains the null.
    result = compare({A: 1.0}, M, frame({A: [0.0, 0.0, 0.0], M: [0.0, 0.0, 0.0]}), NO_PERFORMANCE)
    assert result.beta is None and result.correlation is None
    assert result.portfolio_volatility == pytest.approx(0.0, abs=1e-12)
    assert result.benchmark_volatility == pytest.approx(0.0, abs=1e-12)
    assert sorted(warning_codes(result)) == sorted([ZERO_VARIANCE, BENCHMARK_ZERO_VARIANCE])
    assert M in warning(result, BENCHMARK_ZERO_VARIANCE).message


# --- edge case: a portfolio with zero variance against a moving benchmark (Q5) -------------------


def test_a_constant_portfolio_has_zero_beta_and_null_correlation():
    # Q5 (not in the plan). Holding A returns +0.3% every day (zero variance), benchmark M = 0.01u.
    #   cov(r_p, r_M) = sum (r_p - mean)(r_M - mean_M) / 3 = 0 exactly (every r_p deviation is 0),
    #   so beta = 0 / var_M = 0. The correlation is 0 / (0 x sd_M): undefined, so None.
    #   vol_p = 0 ; vol_M = 0.1833030.
    # Warnings (Q7): ZERO_VARIANCE (the portfolio volatility is 0) and UNDEFINED_CORRELATION naming
    # the portfolio (the correlation is None). Neither is recoverable by Task 3.9 if dropped here.
    result = compare(
        {A: 1.0}, M, frame({A: [0.003, 0.003, 0.003, 0.003], M: scaled(0.01, U)}), NO_PERFORMANCE
    )
    assert result.beta == pytest.approx(0.0, abs=1e-12)
    assert result.beta is not None
    assert result.correlation is None
    assert result.portfolio_volatility == pytest.approx(0.0, abs=1e-12)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert sorted(warning_codes(result)) == sorted([ZERO_VARIANCE, UNDEFINED_CORRELATION])
    assert "portfolio" in warning(result, UNDEFINED_CORRELATION).message
    assert_finite_or_none(result)


def test_offsetting_holdings_make_a_constant_portfolio_with_the_same_outcome():
    # A = 0.01u, B = -0.01u at 0.5 / 0.5: every r_p,t = 0.005 u_t - 0.005 u_t = 0 exactly, although
    # both holdings move. Benchmark M = 0.01v. Same outcome as above: beta 0, correlation None.
    result = compare(
        {A: 0.5, B: 0.5},
        M,
        frame({A: scaled(0.01, U), B: scaled(-0.01, U), M: scaled(0.01, V)}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(0.0, abs=1e-12)
    assert result.beta is not None
    assert result.correlation is None
    assert result.portfolio_volatility == pytest.approx(0.0, abs=1e-12)
    assert sorted(warning_codes(result)) == sorted([ZERO_VARIANCE, UNDEFINED_CORRELATION])


def test_a_constant_holding_in_a_moving_portfolio_adds_no_warning():
    # Q7: A = 0.01u and B = [0.003] * 4 (a constant HOLDING) at 0.5 / 0.5, benchmark M = 0.01u.
    #   r_p = 0.005u + 0.0015 moves, so the portfolio is not constant.
    #   var_p = 0.005^2 x 4/3 ; var_M = 0.01^2 x 4/3 ; cov = 0.005 x 0.01 x 4/3
    #   beta = 0.005 / 0.01 = 0.5 ; rho = 1 ; vol_p = 0.5 x 0.1833030 = 0.0916515.
    # No returned value is 0 or None, so there is nothing to warn about; the constant holding's
    # own correlations belong to risk() on the holdings (Task 3.9).
    result = compare(
        {A: 0.5, B: 0.5},
        M,
        frame({A: scaled(0.01, U), B: [0.003, 0.003, 0.003, 0.003], M: scaled(0.01, U)}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(0.5, abs=1e-6)
    assert result.correlation == pytest.approx(1.0, abs=1e-9)
    assert result.portfolio_volatility == pytest.approx(0.0916515, abs=1e-6)
    assert result.warnings == ()


# --- performance unavailable ---------------------------------------------------------------------


def test_unavailable_performance_leaves_both_performance_fields_none_and_risk_untouched():
    # Q7 and Q8: the PerformanceResult carries window=None and its own PERFORMANCE_UNAVAILABLE
    # warning, which the caller keeps on that object (it is not discarded by compare(); it was
    # never compare()'s to report). compare() returns no performance, adds no warning, and
    # beta/vol are exactly those of the first test (1.6, 0.3458555, 0.1833030).
    unavailable = PerformanceResult(
        None, None, (EngineWarning(PERFORMANCE_UNAVAILABLE, "Performance unavailable: test."),)
    )
    a = combo((0.02, U), (0.01, V))
    c = combo((0.01, U), (-0.02, Z))
    result = compare({A: 0.6, C: 0.4}, M, frame({A: a, C: c, M: scaled(0.01, U)}), unavailable)
    assert result.portfolio_performance is None
    assert result.benchmark_performance is None
    assert result.beta == pytest.approx(1.6, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.3458555, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.warnings == ()


# --- matching by ticker, immutability ------------------------------------------------------------


def test_weights_are_matched_by_ticker_and_column_order_does_not_matter():
    # The first test's data with the columns reordered [M, C, A] (benchmark first) and the weights
    # mapping in reverse order. Matching by position would pair 0.6 with C. Same results.
    a = combo((0.02, U), (0.01, V))
    c = combo((0.01, U), (-0.02, Z))
    result = compare({C: 0.4, A: 0.6}, M, frame({M: scaled(0.01, U), C: c, A: a}), NO_PERFORMANCE)
    assert result.beta == pytest.approx(1.6, abs=1e-6)
    assert result.correlation == pytest.approx(0.8479983, abs=1e-6)
    assert result.portfolio_volatility == pytest.approx(0.3458555, abs=1e-6)


def test_inputs_are_not_modified():
    columns = {A: [0.10, -0.05, 0.02], B: [0.00, 0.05, -0.02], M: MARKET}
    weights = {A: 0.6, B: 0.4}
    risk_frame = frame(columns, start=3)
    performance = perf_inputs(S[2:6], columns)
    risk_before = risk_frame.copy(deep=True)
    performance_before = performance.returns.copy(deep=True)
    weights_before = dict(weights)

    compare(weights, M, risk_frame, performance)

    pd.testing.assert_frame_equal(risk_frame, risk_before)
    pd.testing.assert_frame_equal(performance.returns, performance_before)
    assert weights == weights_before


# --- errors: the benchmark and the tickers --------------------------------------------------------


def test_a_benchmark_without_a_return_column_is_refused():
    with pytest.raises(ValueError, match=rf"(?=.*benchmark)(?=.*{re.escape(M)})"):
        compare({A: 1.0}, M, frame({A: scaled(0.01, U)}), NO_PERFORMANCE)


def test_a_benchmark_missing_from_the_performance_returns_is_refused():
    risk_columns = {A: scaled(0.01, U), M: scaled(0.01, V)}
    performance = perf_inputs(S[2:6], {A: [0.01, 0.02, 0.03]})  # no M column
    with pytest.raises(ValueError, match=rf"(?=.*benchmark)(?=.*{re.escape(M)})"):
        compare({A: 1.0}, M, frame(risk_columns), performance)


def test_a_column_that_is_neither_held_nor_the_benchmark_is_refused():
    columns = {A: scaled(0.01, U), C: scaled(0.01, Z), M: scaled(0.01, V)}
    with pytest.raises(ValueError, match=re.escape(C)):
        compare({A: 1.0}, M, frame(columns), NO_PERFORMANCE)


def test_a_holding_without_return_data_is_refused():
    with pytest.raises(ValueError, match=re.escape(B)):
        compare(
            {A: 0.5, B: 0.5},
            M,
            frame({A: scaled(0.01, U), M: scaled(0.01, V)}),
            NO_PERFORMANCE,
        )


# --- errors: weights, rows, dates and values (as risk()) -----------------------------------------

TWO_HOLDINGS = {A: scaled(0.01, U), B: scaled(0.01, V), M: scaled(0.01, Z)}


@pytest.mark.parametrize(
    ("weights", "pattern"),
    [
        ({A: float("nan"), B: 0.5}, rf"(?=.*{re.escape(A)})(?=.*non-finite)"),
        ({A: float("inf"), B: 0.5}, rf"(?=.*{re.escape(A)})(?=.*non-finite)"),
        ({A: -0.5, B: 1.5}, rf"(?=.*{re.escape(A)})(?=.*negative)"),
        ({A: 0.6, B: 0.6}, r"sum"),
        ({A: 0.3, B: 0.3}, r"sum"),
    ],
    ids=["nan", "inf", "negative", "sum-above-1", "sum-below-1"],
)
def test_invalid_weights_are_refused(weights, pattern):
    with pytest.raises(ValueError, match=pattern):
        compare(weights, M, frame(TWO_HOLDINGS), NO_PERFORMANCE)


def test_a_nan_in_the_benchmark_returns_is_refused_not_dropped_pairwise():
    # S[1] = 01-03, S[2] = 01-04. pandas' cov() would silently skip the NaN row and use three
    # observations for the covariance but another count for the variances. A NaN here means the
    # caller did not align (align() removes such dates for every ticker), so it is refused.
    bad = {A: scaled(0.01, U), M: [0.01, float("nan"), -0.01, 0.01]}
    with pytest.raises(ValueError, match=rf"(?=.*{re.escape(M)})(?=.*2024-01-04)(?=.*gap)"):
        compare({A: 1.0}, M, frame(bad), NO_PERFORMANCE)


def test_a_nan_in_a_holding_is_refused():
    bad = {A: [0.01, 0.01, float("nan"), -0.01], M: scaled(0.01, V)}
    with pytest.raises(ValueError, match=rf"(?=.*{re.escape(A)})(?=.*2024-01-05)(?=.*gap)"):
        compare({A: 1.0}, M, frame(bad), NO_PERFORMANCE)


def test_an_infinite_return_is_refused():
    bad = {A: scaled(0.01, U), M: [float("inf"), 0.01, -0.01, 0.01]}
    with pytest.raises(ValueError, match=rf"(?=.*{re.escape(M)})(?=.*2024-01-03)(?=.*non-finite)"):
        compare({A: 1.0}, M, frame(bad), NO_PERFORMANCE)


def test_fewer_than_two_return_rows_are_refused():
    with pytest.raises(ValueError, match="at least two"):
        compare({A: 1.0}, M, frame({A: [0.01], M: [0.02]}), NO_PERFORMANCE)


def test_a_duplicate_date_is_refused():
    duplicated = pd.DataFrame(
        {A: [0.01, 0.02, 0.03], M: [0.02, 0.01, 0.04]},
        index=pd.DatetimeIndex([S[1], S[1], S[2]]),
    )
    with pytest.raises(ValueError, match=r"(?=.*duplicate)(?=.*2024-01-03)"):
        compare({A: 1.0}, M, duplicated, NO_PERFORMANCE)


# --- errors: the performance returns (as performance()) ------------------------------------------


def test_a_performance_frame_with_a_missing_session_is_refused():
    # Window S[2]..S[5] needs returns on S[3], S[4] and S[5] (2024-01-05, 01-08 and 01-09). Dropping
    # the last row would compound across a hole; the error names the missing date.
    columns = {A: [0.10, -0.05, 0.02], M: MARKET}
    complete = perf_inputs(S[2:6], columns)
    gappy = PerformanceResult(complete.window, complete.returns.iloc[:-1], ())
    with pytest.raises(ValueError, match="2024-01-09"):
        compare({A: 1.0}, M, frame(columns, start=3), gappy)


# --- invariants (Hypothesis) against an exact Fraction oracle ------------------------------------


def exact_cov(x: list[Fraction], y: list[Fraction]) -> Fraction:
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    return sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / (n - 1)


@st.composite
def comparisons(draw):
    k = draw(st.integers(1, 3))
    n = draw(st.integers(2, 30))
    tickers = [A, B, C][:k]
    columns = {t: [draw(st.integers(-50, 50)) / 1000.0 for _ in range(n)] for t in tickers}
    benchmark = [draw(st.integers(-50, 50)) / 1000.0 for _ in range(n)]
    raw = draw(st.lists(st.integers(0, 10), min_size=k, max_size=k).filter(lambda w: sum(w) > 0))
    weights = {t: r / sum(raw) for t, r in zip(tickers, raw, strict=True)}
    return tickers, columns, benchmark, weights


@settings(max_examples=200, deadline=None)
@given(comparisons())
def test_invariants_hold_against_an_exact_oracle(case):
    tickers, columns, benchmark, weights = case
    n = len(benchmark)
    portfolio = [
        sum(Fraction(weights[t]) * Fraction(columns[t][i]) for t in tickers) for i in range(n)
    ]
    bench = [Fraction(x) for x in benchmark]
    cov, var_p, var_b = (
        exact_cov(portfolio, bench),
        exact_cov(portfolio, portfolio),
        exact_cov(bench, bench),
    )
    assume(var_p > Fraction(1, 10**10) and var_b > Fraction(1, 10**10))  # zero has its own tests

    result = compare(weights, M, frame({**columns, M: benchmark}), NO_PERFORMANCE)

    # beta = cov / var_b and rho = cov / sqrt(var_p var_b), with the exact sample statistics.
    assert result.beta == pytest.approx(float(cov / var_b), rel=1e-9, abs=1e-12)
    assert result.correlation == pytest.approx(
        float(cov) / math.sqrt(float(var_p * var_b)), rel=1e-9, abs=1e-12
    )
    # Volatilities: sqrt(252 x variance) on each side.
    assert result.portfolio_volatility == pytest.approx(math.sqrt(252 * float(var_p)), rel=1e-9)
    assert result.benchmark_volatility == pytest.approx(math.sqrt(252 * float(var_b)), rel=1e-9)
    # beta = rho x (sigma_p / sigma_b), from the reported numbers alone.
    assert result.beta == pytest.approx(
        result.correlation * result.portfolio_volatility / result.benchmark_volatility,
        rel=1e-9,
        abs=1e-12,
    )
    # A correlation stays within [-1, 1] up to float64 rounding.
    assert abs(result.correlation) <= 1.0 + 1e-12
    assert result.warnings == ()


# --- the round trip through align() and performance_window() -------------------------------------


def make_price_series(ticker: str, prices: dict[int, float]) -> PriceSeries:
    """Bars on S[k] for each k in `prices`; raw close equals adjusted close."""
    index = pd.DatetimeIndex([S[k] for k in prices])
    values = list(prices.values())
    return PriceSeries(
        ticker, "synthetic-test", pd.DataFrame({"close": values, "adj_close": values}, index=index)
    )


def test_compare_works_on_the_real_aligned_output_when_the_benchmark_lists_later():
    # HOLD has bars on S[0]..S[99]. BENCH has the SAME prices but only from S[20] (a later listing).
    # Daily returns alternate: +1% on odd sessions, -1% on even ones (r_t for t = 1..99).
    # The caller aligns the holding AND the benchmark together (Q1), so both windows start at the
    # later listing: risk window S[21]..S[99] = 79 returns (the base is BENCH's first date S[20]),
    # performance window S[20]..S[99] = 80 sessions. On those dates the two return series are
    # identical, so beta = 1 and rho = 1.
    # Total return over S[20]..S[99]: odd t in 21..99 is 40 gains of +1% and even t in 22..98 is
    # 39 losses of -1%: 1.01^40 x 0.99^39 - 1. ln(1.01) x 40 = 0.3980132 ; ln(0.99) x 39 =
    # -0.3919631 ; sum 0.0060501 ; exp = 1.0060685 -> 0.0060685. Both sides are equal.
    prices = {0: 100.0}
    for k in range(1, 100):
        prices[k] = prices[k - 1] * (1.01 if k % 2 == 1 else 0.99)
    hold = make_price_series("HOLD.DEMO", prices)
    bench = make_price_series("BENCH.DEMO", {k: p for k, p in prices.items() if k >= 20})
    series = [hold, bench]

    alignment = align(series, S[0], S[99])
    performance = performance_window(series, S[0], S[99])
    assert alignment.risk_window.start == S[21]
    assert alignment.risk_window.observations == 79
    assert performance.window == PerformanceWindow(S[20], S[99], 80)

    result = compare({"HOLD.DEMO": 1.0}, "BENCH.DEMO", alignment.returns, performance)
    assert result.beta == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.correlation == pytest.approx(1.0, abs=1e-9)
    assert result.portfolio_performance.total_return == pytest.approx(0.0060685, abs=1e-6)
    assert result.benchmark_performance.total_return == pytest.approx(
        result.portfolio_performance.total_return, rel=1e-9, abs=1e-12
    )
    assert dates_of(result.portfolio_performance.growth) == list(S[20:100])
    assert dates_of(result.benchmark_performance.growth) == list(S[20:100])


# --- stage-2 regressions from review (proposed; awaiting approval) -------------------------------
#
# P2 (required): the exact integer behind the correlation's sign can exceed float64. A value such as
# 1e-150 has an exact denominator near 2^550, which sets the common integer scale for the whole
# frame; with 0.01-sized returns beside it the exact sum of products is far above 1.8e308, although
# the correlation itself is just +1 or -1. Converting that integer to float raised OverflowError
# (not even the contract's ValueError). The sign must come from the integer itself.


@pytest.mark.parametrize(
    ("sign", "expected"), [(1.0, 1.0), (-1.0, -1.0)], ids=["positive", "negative"]
)
def test_a_correlation_whose_exact_numerator_exceeds_float64_keeps_its_sign(sign, expected):
    # A = sign x 0.02u, C = 1e-150 v, weights 0.5 / 0.5, benchmark M = 0.01u.
    #   r_p = sign x 0.01u + 5e-151 v (v is orthogonal to u: u . v = 0)
    #   cov(r_p, M) = sign x 0.01 x 0.01 x 4/3 ; var_M = 0.01^2 x 4/3
    #   beta = sign x 0.01^2 / 0.01^2 = sign
    #   var_p = (0.01^2 + (5e-151)^2) x 4/3, so rho = sign / sqrt(1 + 2.5e-297) = sign to float64
    #   vol_p = sqrt(252 x 1e-4 x 4/3) = 0.1833030 (C adds (5e-151)^2, invisible) ; vol_M the same.
    # C's variance, 1e-300 x 4/3, is a normal float64, so risk() accepts it; only the exact integer
    # scale (about 2^550) is extreme.
    result = compare(
        {A: 0.5, C: 0.5},
        M,
        frame({A: scaled(sign * 0.02, U), C: scaled(1e-150, V), M: scaled(0.01, U)}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(expected, rel=1e-9, abs=1e-12)
    assert result.correlation == pytest.approx(expected, rel=1e-9, abs=1e-12)
    assert result.portfolio_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.benchmark_volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.warnings == ()


# Optional, separate improvement: the correlation's magnitude is sqrt(rho^2), and a rho^2 below the
# smallest float64 (about 4.9e-324) rounds to 0.0 even when rho (about 1e-162 and up) is a normal
# number. The magnitude must be taken from the exact ratio without that intermediate rounding.


def test_a_tiny_correlation_is_not_flushed_to_zero_by_squaring_it():
    # M = [0.01, -0.01, 0, 0] (mean 0, var_M = (1e-4 + 1e-4) / 3 = 6.667e-5)
    # A = [2e-200, 0, 0.02, -0.02] (mean 5e-201, var_A = 2 x 4e-4 / 3 = 2.667e-4 to 200 digits)
    # Only the first product is nonzero: sum A_t M_t = 2e-200 x 0.01 = 2e-202, and M has mean 0,
    # so cov = 2e-202 / 3 = 6.667e-203.
    #   beta = cov / var_M = 2e-202 / 2e-4 = 1e-198
    #   rho  = 6.667e-203 / sqrt(2.667e-4 x 6.667e-5) = 6.667e-203 / 1.3333e-4 = 5e-199
    # rho^2 = 2.5e-397 is below the smallest float64, so squaring first gives 0.0; rho itself is a
    # normal float64. vol_A = sqrt(252 x 2.667e-4) = sqrt(0.0672) = 0.2592296.
    result = compare(
        {A: 1.0},
        M,
        frame({A: [2e-200, 0.0, 0.02, -0.02], M: [0.01, -0.01, 0.0, 0.0]}),
        NO_PERFORMANCE,
    )
    assert result.beta == pytest.approx(1e-198, rel=1e-9, abs=0.0)
    assert result.correlation == pytest.approx(5e-199, rel=1e-9, abs=0.0)
    assert result.correlation > 0.0
    assert result.portfolio_volatility == pytest.approx(0.2592296, abs=1e-6)
    assert result.warnings == ()
