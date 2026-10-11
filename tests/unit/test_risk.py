"""Task 3.5 (stage 1): risk over the risk window (PLAN section 6, "Annualized volatility" and
"Risk contribution" rows, the "Edge cases" table, data rules 2, 3 and 8).

Interface these tests encode (proposed, Q1-Q2; awaiting approval)
-----------------------------------------------------------------
    risk(weights, returns) -> Risk                            # copilot.engine.risk

* `weights`: mapping ticker -> weight, one entry per column of `returns`, summing to 1.
* `returns`: the risk-window frame `align()` returns (`Alignment.returns`): one column per ticker,
  one row per common return date. Rows need not be consecutive sessions; the risk window may skip
  dates dropped for gaps (rule 3).
* `Risk.covariance`: pd.DataFrame, the DAILY sample covariance (ddof=1), rows and columns in
  return-column order.
* `Risk.volatility`: float, annualized, sqrt(w' S w) x sqrt(252).
* `Risk.risk_contributions`: dict ticker -> float in column order, or None (zero variance).
* `Risk.correlations`: dict ticker -> dict ticker -> float | None. None marks an undefined
  correlation (a ticker with zero variance, including its own diagonal entry). Never NaN.
* `Risk.warnings`: tuple of `EngineWarning`, at most one per code. Codes `ZERO_VARIANCE` and
  `UNDEFINED_CORRELATION` are exported by `copilot.engine.risk`.

Proposed decisions (Q1-Q10; recorded as recommended, pending the user's approval)
---------------------------------------------------------------------------------
Q1 signature as above; `risk()` does not take the `RiskWindow`, and the 60-observation minimum
   stays with `align()`. `risk()` itself needs at least 2 rows (ddof=1).
Q2 return shape as above: None, not NaN, for null values, so no NaN leaves the engine.
Q3 "zero variance" is decided exactly, without a tolerance, separately for tickers and for the
   portfolio. A naive variance of a constant column is not always 0.0 (np.var of [0.003] * 3 is
   2.8e-37), so comparing a computed variance to 0.0 is not enough.
   * A ticker has zero variance when all its returns are equal. Its whole covariance row and
     column (diagonal included) are reported as 0, its correlations are None, and
     UNDEFINED_CORRELATION names it. Its RC is 0 by formula when the portfolio is not constant.
   * The portfolio has zero variance when all its daily returns r_p,t = sum_i w_i r_i,t (float64)
     are equal. Volatility is 0, RC is None, and ZERO_VARIANCE is raised. This says nothing about
     the holdings: a constant portfolio can be built from holdings that move, and their
     covariance entries are reported as computed (nonzero) and their correlations stay defined.
   * The two are independent: either, both or neither may apply.
Q4 weights as in Task 3.4: finite, non-negative, the same tickers as the columns, and
   |sum(w) - 1| <= 1e-9 (absolute). Zero weights are valid. Weights are not renormalized.
Q5 any NaN or +/-inf return is refused (pandas' `cov()` would silently use pairwise-complete rows,
   mixing windows). Duplicate dates are refused (one observation would be counted twice).
Q6 a covariance that overflows float64 is refused ("covariance"); `risk()` returns finite numbers
   or None, never inf or NaN.
Q7 the tests beyond the plan row (validation, single holding, zero weight, nonzero constant
   returns, immutability, the overflow case, the align() round trip) are kept.
Q8 a NONCONSTANT portfolio whose computed w' S w is <= 0 is refused with a ValueError whose message
   contains "numerical" and "variance". It is never reported as ZERO_VARIANCE (the returns visibly
   move, so a zero volatility would be false) and never square-rooted. Rounding can only produce
   this when the true variance is negligible against the covariance entries; there is no
   tolerance band, so any positive computed variance, however small, is reported as computed.
   No input reliably forces a nonpositive result from every correct computation, so the test
   replaces the private seam `copilot.engine.risk._portfolio_variance` (any arguments -> float)
   with one returning 0.0 or a negative number. Only that name is pinned, not its signature.
Q9 cases whose volatility is far below 1 (about 1e-5) are compared in units of 1e-6 (vol x 1e6
   against the hand value, abs=1e-6), because a plain abs=1e-6 would accept almost any answer.
   This is a deliberate tightening, not the rule-8 hand-example tolerance unchanged: abs=1e-6 on
   vol x 1e6 is an effective absolute tolerance of 1e-12 on the raw volatility (about 1e-7
   relative at these magnitudes). The expected values are precise enough to support it.
Q10 weights are looked up by ticker: a weights mapping in a different order than the columns
   gives the same result, and output keys follow the column order.

Out of scope here: a zero-variance BENCHMARK (beta and correlation null) belongs to Task 3.7.

Error contract (proposed)
-------------------------
Every refusal is a plain `ValueError`. Checks, first failure raised, message must contain:
1. Weights: non-finite (ticker, "non-finite"); negative (ticker, "negative"); tickers that differ
   from the columns (the tickers); |sum - 1| > 1e-9 ("sum").
2. Rows: fewer than two ("at least two").
3. Dates: a duplicate date ("duplicate" and the date).
4. Values, date order then column order: NaN (ticker and date); +/-inf (ticker, date,
   "non-finite").
5. Covariance not finite ("covariance").
6. Portfolio daily returns not all equal, but computed w' S w <= 0 ("numerical" and "variance";
   Q8).

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* Sample covariance: S_ij = sum_t (r_i,t - mean_i)(r_j,t - mean_j) / (n - 1).
  Portfolio daily variance w' S w ; volatility = sqrt(252 x w' S w).
  RC_i = w_i (S w)_i / (w' S w) ; sum RC = 1 ; rho_ij = S_ij / sqrt(S_ii S_jj).
* Most hand cases use 4 observations built from three zero-mean, mutually orthogonal patterns:
      u = [+1, +1, -1, -1]   v = [+1, -1, +1, -1]   z = [+1, -1, -1, +1]
  Each has mean 0 and sum of squares 4, so for a x pattern the variance is 4 a^2 / 3, and two
  different patterns have covariance 0 (exactly uncorrelated). 0.01 x u has variance 4e-4 / 3.
* Hand-computed examples use abs=1e-6; identities rel=1e-9 / abs=1e-12 (PLAN section 6, rule 8).
  No float is compared for exact equality.
"""

import math
import re
from datetime import date
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

import copilot.engine.risk as risk_module
from copilot.engine.alignment import align
from copilot.engine.risk import UNDEFINED_CORRELATION, ZERO_VARIANCE, risk
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO"

U = [1.0, 1.0, -1.0, -1.0]
V = [1.0, -1.0, 1.0, -1.0]
Z = [1.0, -1.0, -1.0, 1.0]


def scaled(a: float, pattern: list[float]) -> list[float]:
    return [a * x for x in pattern]


def frame(columns: dict[str, list[float]]) -> pd.DataFrame:
    """Returns dated on consecutive 2024 sessions from S[1] (dates do not enter the formulas)."""
    n = len(next(iter(columns.values())))
    return pd.DataFrame(columns, index=pd.DatetimeIndex(S[1 : n + 1]), dtype="float64")


def warning_codes(result) -> list[str]:
    return [w.code for w in result.warnings]


def warning(result, code):
    matches = [w for w in result.warnings if w.code == code]
    assert len(matches) == 1, f"expected exactly one {code} warning, got {result.warnings}"
    return matches[0]


# --- the plan's risk-contribution examples -----------------------------------------------------


def test_weights_08_02_equal_vol_uncorrelated_give_0941_0059():
    # PLAN: equal vol, uncorrelated -> RC_i = w_i^2 / sum w_j^2.
    # A = 0.01 u, B = 0.01 v. var_A = var_B = 4e-4 / 3 =: s. cov_AB = 0 (u . v = 0).
    # S w = [0.8 s, 0.2 s] ; w' S w = 0.64 s + 0.04 s = 0.68 s.
    # RC_A = 0.64 / 0.68 = 0.9411765 ; RC_B = 0.04 / 0.68 = 0.0588235.
    # Volatility = sqrt(252 x 0.68 x 4e-4 / 3) = sqrt(0.022848) = 0.1511555.
    result = risk({A: 0.8, B: 0.2}, frame({A: scaled(0.01, U), B: scaled(0.01, V)}))
    assert result.risk_contributions[A] == pytest.approx(0.9411765, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0588235, abs=1e-6)
    assert result.volatility == pytest.approx(0.1511555, abs=1e-6)
    assert result.correlations[A][B] == pytest.approx(0.0, abs=1e-12)
    assert result.warnings == ()


def test_equal_weights_equal_vol_uncorrelated_give_rc_equal_to_the_weights():
    # PLAN: equal weights, equal vol, uncorrelated -> RC = w.
    # A = 0.01 u, B = 0.01 v, C = 0.01 z, weights 1/3 each. Each variance s = 4e-4 / 3, all
    # covariances 0. w' S w = 3 x (1/9) s = s / 3 = 4e-4 / 9.
    # RC_i = (1/9) s / (s / 3) = 1/3 = 0.3333333 for each.
    # Volatility = sqrt(252 x 4e-4 / 9) = sqrt(0.0112) = 0.1058301.
    third = 1.0 / 3.0
    result = risk(
        {A: third, B: third, C: third},
        frame({A: scaled(0.01, U), B: scaled(0.01, V), C: scaled(0.01, Z)}),
    )
    assert list(result.risk_contributions) == [A, B, C]
    for ticker in (A, B, C):
        assert result.risk_contributions[ticker] == pytest.approx(0.3333333, abs=1e-6)
    assert result.volatility == pytest.approx(0.1058301, abs=1e-6)


def test_uncorrelated_unequal_vol_follow_the_closed_form():
    # PLAN section 9: uncorrelated RC_i = w_i^2 s_i^2 / sum w_j^2 s_j^2.
    # A = 0.01 u -> var 4e-4 / 3 ; B = 0.02 v -> var 16e-4 / 3. Weights 0.5 / 0.5.
    # w^2 var: A 0.25 x 4/3 = 1/3 (x 1e-4) ; B 0.25 x 16/3 = 4/3 (x 1e-4). Sum 5/3 (x 1e-4).
    # RC_A = (1/3) / (5/3) = 0.2 ; RC_B = (4/3) / (5/3) = 0.8.
    # Volatility (rho = 0 closed form sqrt(w_A^2 s_A^2 + w_B^2 s_B^2)):
    #   sqrt(252 x 5e-4 / 3) = sqrt(0.042) = 0.2049390.
    result = risk({A: 0.5, B: 0.5}, frame({A: scaled(0.01, U), B: scaled(0.02, V)}))
    assert result.risk_contributions[A] == pytest.approx(0.2, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.8, abs=1e-6)
    assert result.volatility == pytest.approx(0.2049390, abs=1e-6)


# --- volatility -----------------------------------------------------------------------------


def test_perfect_correlation_gives_the_weighted_sum_of_volatilities():
    # PLAN: two-asset closed form at rho = 1: s_p = w_A s_A + w_B s_B.
    # A = 0.01 u, B = 0.03 u. Daily s_A = 0.01 sqrt(4/3), s_B = 0.03 sqrt(4/3).
    # s_p = 0.5 x 0.01 sqrt(4/3) + 0.5 x 0.03 sqrt(4/3) = 0.02 sqrt(4/3) daily.
    # Annualized: 0.02 x sqrt(4/3) x sqrt(252) = 0.02 x sqrt(336) = sqrt(0.1344) = 0.3666061.
    # cov_AB = 0.01 x 0.03 x 4/3 = 4e-4 ; rho = 1.
    # RC_i = w_i s_i / s_p at rho = 1: RC_A = 0.5 x 0.01 / 0.02 = 0.25 ; RC_B = 0.75.
    result = risk({A: 0.5, B: 0.5}, frame({A: scaled(0.01, U), B: scaled(0.03, U)}))
    assert result.volatility == pytest.approx(0.3666061, abs=1e-6)
    assert result.covariance.loc[A, B] == pytest.approx(4e-4, abs=1e-12)
    assert result.correlations[A][B] == pytest.approx(1.0, abs=1e-9)
    assert result.risk_contributions[A] == pytest.approx(0.25, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.75, abs=1e-6)


def test_covariance_is_the_sample_covariance_around_nonzero_means():
    # A = [0.01, 0.03, 0.02], mean 0.02, deviations [-0.01, +0.01, 0].
    # B = [0.02, 0.00, 0.04], mean 0.02, deviations [0, -0.02, +0.02].
    # n - 1 = 2:
    #   var_A = (1e-4 + 1e-4 + 0) / 2 = 1e-4
    #   var_B = (0 + 4e-4 + 4e-4) / 2 = 4e-4
    #   cov   = ((-0.01)(0) + (0.01)(-0.02) + (0)(0.02)) / 2 = -2e-4 / 2 = -1e-4
    #   rho   = -1e-4 / (0.01 x 0.02) = -0.5
    # (ddof=0 would give 0.667e-4 / 2.667e-4 / -0.667e-4 and fail.)
    # Weights 0.6 / 0.4:
    #   S w = [0.6e-4 - 0.4e-4, -0.6e-4 + 1.6e-4] = [0.2e-4, 1.0e-4]
    #   w' S w = 0.6 x 0.2e-4 + 0.4 x 1.0e-4 = 0.52e-4
    #   RC_A = 0.12 / 0.52 = 0.2307692 ; RC_B = 0.40 / 0.52 = 0.7692308
    #   cross-check: r_p = [0.014, 0.018, 0.028], mean 0.02, dev [-0.006, -0.002, 0.008],
    #   squares 36e-6 + 4e-6 + 64e-6 = 104e-6, / 2 = 52e-6. Same.
    #   Volatility = sqrt(252 x 5.2e-5) = sqrt(0.013104) = 0.1144727.
    result = risk({A: 0.6, B: 0.4}, frame({A: [0.01, 0.03, 0.02], B: [0.02, 0.00, 0.04]}))
    assert list(result.covariance.index) == [A, B]
    assert list(result.covariance.columns) == [A, B]
    assert result.covariance.loc[A, A] == pytest.approx(1e-4, abs=1e-12)
    assert result.covariance.loc[B, B] == pytest.approx(4e-4, abs=1e-12)
    assert result.covariance.loc[A, B] == pytest.approx(-1e-4, abs=1e-12)
    assert result.covariance.loc[B, A] == pytest.approx(-1e-4, abs=1e-12)
    assert result.correlations[A][B] == pytest.approx(-0.5, abs=1e-6)
    assert result.correlations[B][A] == pytest.approx(-0.5, abs=1e-6)
    assert result.correlations[A][A] == pytest.approx(1.0, abs=1e-9)
    assert result.risk_contributions[A] == pytest.approx(0.2307692, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.7692308, abs=1e-6)
    assert result.volatility == pytest.approx(0.1144727, abs=1e-6)


def test_a_single_holding_with_two_observations_uses_ddof_1():
    # A = [0.01, 0.03], mean 0.02, deviations +/-0.01. var = (1e-4 + 1e-4) / (2 - 1) = 2e-4.
    # (ddof=0 would give 1e-4.) Volatility = sqrt(252 x 2e-4) = sqrt(0.0504) = 0.2244994.
    # One holding: RC_A = 1 x var / var = 1. Its correlation with itself is 1.
    result = risk({A: 1.0}, frame({A: [0.01, 0.03]}))
    assert result.covariance.loc[A, A] == pytest.approx(2e-4, abs=1e-12)
    assert result.volatility == pytest.approx(0.2244994, abs=1e-6)
    assert result.risk_contributions == {A: pytest.approx(1.0, abs=1e-12)}
    assert result.correlations[A][A] == pytest.approx(1.0, abs=1e-9)


def test_a_zero_weight_holding_has_zero_rc_and_does_not_change_volatility():
    # A = 0.01 u (var 4e-4 / 3), B = 0.02 v. Weights 1.0 / 0.0.
    # w' S w = var_A = 4e-4 / 3. Volatility = sqrt(252 x 4e-4 / 3) = sqrt(0.0336) = 0.1833030.
    # RC_A = 1 ; RC_B = 0 x (S w)_B / ... = 0. B's correlation with A is still defined (0).
    result = risk({A: 1.0, B: 0.0}, frame({A: scaled(0.01, U), B: scaled(0.02, V)}))
    assert result.volatility == pytest.approx(0.1833030, abs=1e-6)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-12)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-12)
    assert result.correlations[A][B] == pytest.approx(0.0, abs=1e-12)


def test_weights_are_matched_by_ticker_not_by_position():
    # Q10: the nonzero-mean case above with the weights mapping in reverse order {B: 0.4, A: 0.6}
    # and columns [A, B]. Matching by position would give A 0.4 / B 0.6 and
    # w' S w = 0.16e-4 + 0.36 x 4e-4 - 0.48e-4 = 1.12e-4 instead of 0.52e-4.
    # Expected values are unchanged: RC_A = 0.2307692, RC_B = 0.7692308, vol = 0.1144727, and
    # the output keys follow the columns, [A, B].
    result = risk({B: 0.4, A: 0.6}, frame({A: [0.01, 0.03, 0.02], B: [0.02, 0.00, 0.04]}))
    assert list(result.risk_contributions) == [A, B]
    assert list(result.correlations) == [A, B]
    assert result.risk_contributions[A] == pytest.approx(0.2307692, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.7692308, abs=1e-6)
    assert result.volatility == pytest.approx(0.1144727, abs=1e-6)


# --- edge case: negative risk contribution ---------------------------------------------------


def test_a_negative_risk_contribution_is_reported_negative_and_not_clamped():
    # PLAN edge case: an offsetting holding has RC < 0, never clamped; sum RC = 1.
    # A = 0.02 u = [0.02, 0.02, -0.02, -0.02]        var_A = 16e-4 / 3
    # B = 0.01 (v - u) = [0, -0.02, 0.02, 0]          var_B = 1e-4 x (4 + 4) / 3 = 8e-4 / 3
    # cov_AB = 0.02 x 0.01 x (u . v - u . u) / 3 = 2e-4 x (0 - 4) / 3 = -8e-4 / 3
    # rho = (-8/3) / sqrt((16/3)(8/3)) = -8 / sqrt(128) = -1 / sqrt(2) = -0.7071068
    # Weights 0.8 / 0.2 (in units of 1e-4 / 3):
    #   (S w)_A = 0.8 x 16 + 0.2 x (-8) = 12.8 - 1.6 = 11.2
    #   (S w)_B = 0.8 x (-8) + 0.2 x 8 = -6.4 + 1.6 = -4.8
    #   w' S w  = 0.8 x 11.2 + 0.2 x (-4.8) = 8.96 - 0.96 = 8.0
    #   RC_A = 8.96 / 8 = 1.12 ; RC_B = -0.96 / 8 = -0.12 ; sum = 1.
    # Volatility = sqrt(252 x 8e-4 / 3) = sqrt(0.0672) = 0.2592296.
    # Cross-check: r_p = 0.8 A + 0.2 B = [0.016, 0.012, -0.012, -0.016], mean 0,
    #   squares 2.56e-4 + 1.44e-4 + 1.44e-4 + 2.56e-4 = 8e-4, / 3. Same.
    b = [0.01 * (v - u) for u, v in zip(U, V, strict=True)]
    result = risk({A: 0.8, B: 0.2}, frame({A: scaled(0.02, U), B: b}))
    assert result.risk_contributions[B] == pytest.approx(-0.12, abs=1e-6)
    assert result.risk_contributions[B] < 0.0
    assert result.risk_contributions[A] == pytest.approx(1.12, abs=1e-6)
    assert result.risk_contributions[A] > 1.0
    assert sum(result.risk_contributions.values()) == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.correlations[A][B] == pytest.approx(-0.7071068, abs=1e-6)
    assert result.volatility == pytest.approx(0.2592296, abs=1e-6)
    assert result.warnings == ()


# --- edge case: zero portfolio variance ------------------------------------------------------


def test_all_returns_zero_gives_zero_volatility_null_rc_and_both_warnings():
    # PLAN edge case: zero portfolio variance -> volatility 0, RC null with ZERO_VARIANCE,
    # no division. Both tickers also have zero variance, so every correlation is null with
    # UNDEFINED_CORRELATION naming both. Covariance entries are 0.
    result = risk({A: 0.6, B: 0.4}, frame({A: [0.0, 0.0, 0.0], B: [0.0, 0.0, 0.0]}))
    assert result.volatility == pytest.approx(0.0, abs=1e-12)
    assert result.volatility >= 0.0
    assert result.risk_contributions is None
    assert np.allclose(result.covariance.to_numpy(), 0.0, rtol=0.0, atol=1e-12)
    for i in (A, B):
        for j in (A, B):
            assert result.correlations[i][j] is None
    assert sorted(warning_codes(result)) == sorted([ZERO_VARIANCE, UNDEFINED_CORRELATION])
    message = warning(result, UNDEFINED_CORRELATION).message
    assert A in message and B in message


def test_offsetting_holdings_give_zero_portfolio_variance_with_defined_correlation():
    # A = 0.01 u, B = -0.01 u, weights 0.5 / 0.5. Every r_p,t = 0.005 x u_t - 0.005 x u_t = 0
    # exactly, so the portfolio variance is zero although each holding moves.
    # Algebra: w' S w = 0.25 s + 0.25 s + 2 x 0.25 x (-s) = 0 with s = 4e-4 / 3. In float64 this
    # sum could round to a tiny negative number; it must not become sqrt(negative) = NaN.
    # Expect volatility 0, RC None, ZERO_VARIANCE only; rho_AB = -1 is defined.
    result = risk({A: 0.5, B: 0.5}, frame({A: scaled(0.01, U), B: scaled(-0.01, U)}))
    assert result.volatility == pytest.approx(0.0, abs=1e-12)
    assert result.volatility >= 0.0
    assert result.risk_contributions is None
    assert result.correlations[A][B] == pytest.approx(-1.0, abs=1e-9)
    assert result.covariance.loc[A, A] == pytest.approx(4e-4 / 3, abs=1e-12)
    assert warning_codes(result) == [ZERO_VARIANCE]


def test_constant_nonzero_returns_are_zero_variance_even_when_a_naive_variance_is_not():
    # One holding returning +0.3% on each of 3 days. Its true variance is 0, but
    # np.var([0.003] * 3, ddof=1) = 2.8e-37 in float64 (the mean 0.009 / 3 rounds). A test of
    # "computed variance == 0.0" would report RC = 1 and a volatility of ~8e-18 here.
    # Expect volatility 0, RC None, its own correlation None, both warnings (Q3).
    result = risk({A: 1.0}, frame({A: [0.003, 0.003, 0.003]}))
    assert result.volatility == pytest.approx(0.0, abs=1e-12)
    assert result.risk_contributions is None
    assert result.correlations[A][A] is None
    assert sorted(warning_codes(result)) == sorted([ZERO_VARIANCE, UNDEFINED_CORRELATION])


def test_a_constant_nonzero_portfolio_from_moving_holdings_keeps_their_covariance():
    # Q3: the portfolio is constant, the holdings are not. Dyadic values (exact in binary), so
    # every float64 r_p,t is exactly equal:
    #   A = 0.03125 + 0.015625 u = [0.046875, 0.046875, 0.015625, 0.015625]
    #   B = 0.015625 - 0.015625 u = [0, 0, 0.03125, 0.03125]
    #   r_p = 0.5 A + 0.5 B = [0.0234375] x 4 (constant, NOT zero: +2.34% a day)
    # Holdings: deviations are +/-0.015625 u and -/+0.015625 u, so
    #   var_A = var_B = 0.015625^2 x 4 / 3 = 2^-12 x 4 / 3 = 3.255208e-4
    #   cov_AB = -3.255208e-4 ; rho_AB = -1 (defined: neither holding is constant).
    # Expect volatility 0, RC None, ZERO_VARIANCE only (no UNDEFINED_CORRELATION), and the
    # holding covariance reported as computed, not zeroed.
    a = [0.03125 + 0.015625 * x for x in U]
    b = [0.015625 - 0.015625 * x for x in U]
    result = risk({A: 0.5, B: 0.5}, frame({A: a, B: b}))
    assert result.volatility == pytest.approx(0.0, abs=1e-12)
    assert result.volatility >= 0.0
    assert result.risk_contributions is None
    assert result.covariance.loc[A, A] == pytest.approx(3.255208e-4, abs=1e-6)
    assert result.covariance.loc[A, A] == pytest.approx(2.0**-12 * 4 / 3, rel=1e-9, abs=1e-12)
    assert result.covariance.loc[B, B] == pytest.approx(2.0**-12 * 4 / 3, rel=1e-9, abs=1e-12)
    assert result.covariance.loc[A, B] == pytest.approx(-(2.0**-12) * 4 / 3, rel=1e-9, abs=1e-12)
    assert result.correlations[A][B] == pytest.approx(-1.0, abs=1e-9)
    assert result.correlations[A][A] == pytest.approx(1.0, abs=1e-9)
    assert warning_codes(result) == [ZERO_VARIANCE]


# --- small positive variance, cancellation, and the nonpositive-variance policy (Q8, Q9) -----


def test_a_small_positive_variance_without_cancellation_is_reported_not_zeroed():
    # A = 1e-6 u: var = (1e-6)^2 x 4 / 3 = 4e-12 / 3. No tolerance band (Q8), so this is an
    # ordinary portfolio: RC = 1, no warnings.
    # Volatility = sqrt(252 x 4e-12 / 3) = sqrt(3.36e-10) = 1.8330303e-5,
    # i.e. 18.3303028 in units of 1e-6 (Q9).
    result = risk({A: 1.0}, frame({A: scaled(1e-6, U)}))
    assert result.volatility * 1e6 == pytest.approx(18.3303028, abs=1e-6)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.warnings == ()


def test_small_returns_give_the_same_risk_contributions_as_large_ones():
    # Test 1 scaled down by 1e4: A = 1e-6 u, B = 1e-6 v, weights 0.8 / 0.2. RC does not depend on
    # scale (numerator and denominator both scale by 1e-8), so RC = 0.64 / 0.68 and 0.04 / 0.68
    # exactly as in test 1. Volatility = 1e-4 x 0.1511555 = 1.511555e-5 -> 15.1155549 (x 1e6).
    result = risk({A: 0.8, B: 0.2}, frame({A: scaled(1e-6, U), B: scaled(1e-6, V)}))
    assert result.risk_contributions[A] == pytest.approx(0.9411765, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0588235, abs=1e-6)
    assert result.volatility * 1e6 == pytest.approx(15.1155549, abs=1e-6)
    assert result.warnings == ()


def test_a_nonconstant_cancelling_portfolio_keeps_its_small_positive_variance():
    # Large holdings that almost cancel, leaving a small moving residual:
    #   A = 0.01 u + 1e-6 v = [0.010001, 0.009999, -0.009999, -0.010001]
    #   B = -0.01 u        = [-0.01, -0.01, 0.01, 0.01]     weights 0.5 / 0.5
    #   r_p = 0.5e-6 v = [+5e-7, -5e-7, +5e-7, -5e-7]       NOT constant, so not ZERO_VARIANCE
    # Using u . u = v . v = 4 and u . v = 0, divided by n - 1 = 3:
    #   var_A = (1e-4 + 1e-12) x 4 / 3 ; var_B = 1e-4 x 4 / 3 ; cov_AB = -1e-4 x 4 / 3
    #   w' S w = 0.25 (var_A + var_B + 2 cov_AB) = 0.25 x 1e-12 x 4 / 3 = 1e-12 / 3
    #   (the 1e-4 terms cancel; float64 keeps about 8 correct digits of the 1e-12 residual)
    #   (S w)_A = 0.5 (var_A + cov_AB) = 0.5 x 1e-12 x 4 / 3 ; (S w)_B = 0.5 (cov_AB + var_B) = 0
    #   RC_A = 0.5 x (2e-12 / 3) / (1e-12 / 3) = 1 ; RC_B = 0
    #   rho_AB = -1e-4 / sqrt((1e-4 + 1e-12) 1e-4) = -1 / sqrt(1 + 1e-8) = -0.999999995
    #   Volatility = sqrt(252 x 1e-12 / 3) = sqrt(8.4e-11) = 9.1651514e-6 -> 9.1651514 (x 1e6).
    a = [0.01 * x + 1e-6 * y for x, y in zip(U, V, strict=True)]
    result = risk({A: 0.5, B: 0.5}, frame({A: a, B: scaled(-0.01, U)}))
    assert result.volatility * 1e6 == pytest.approx(9.1651514, abs=1e-6)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-6)
    assert result.correlations[A][B] == pytest.approx(-0.999999995, abs=1e-6)
    assert result.warnings == ()


@pytest.mark.parametrize("computed", [0.0, -1e-30, -1e-20])
def test_a_nonconstant_portfolio_with_nonpositive_computed_variance_is_refused(
    monkeypatch, computed
):
    # Q8: the daily returns of 0.8 A + 0.2 B (test 1 data) move, so a computed w' S w <= 0 can
    # only be a numerical failure. It must raise, never report volatility 0 or ZERO_VARIANCE,
    # and never take sqrt of a negative number. The seam is replaced because no input forces a
    # nonpositive result from every correct computation.
    monkeypatch.setattr(risk_module, "_portfolio_variance", lambda *args, **kwargs: computed)
    with pytest.raises(ValueError, match=r"(?=.*numerical)(?=.*variance)"):
        risk({A: 0.8, B: 0.2}, frame({A: scaled(0.01, U), B: scaled(0.01, V)}))


def test_a_constant_portfolio_is_zero_variance_whatever_the_computed_variance(monkeypatch):
    # Q3 and Q8 together: constancy of r_p is decided from the returns, so a constant portfolio
    # (test 10 data) is ZERO_VARIANCE even when the computed w' S w comes out negative.
    monkeypatch.setattr(risk_module, "_portfolio_variance", lambda *args, **kwargs: -1e-20)
    result = risk({A: 0.5, B: 0.5}, frame({A: scaled(0.01, U), B: scaled(-0.01, U)}))
    assert result.volatility == pytest.approx(0.0, abs=1e-12)
    assert result.risk_contributions is None
    assert warning_codes(result) == [ZERO_VARIANCE]


# --- edge case: a holding with zero return variance ------------------------------------------


def test_a_zero_variance_holding_has_null_correlations_and_zero_rc():
    # PLAN edge case: correlations null with UNDEFINED_CORRELATION; covariance terms valid; its
    # RC is 0 by formula.
    # A = 0.01 u (var s = 4e-4 / 3), B = [0, 0, 0, 0]. Weights 0.7 / 0.3.
    # S = [[s, 0], [0, 0]] ; S w = [0.7 s, 0] ; w' S w = 0.49 s.
    # RC_A = 0.7 x 0.7 s / 0.49 s = 1 ; RC_B = 0.3 x 0 / 0.49 s = 0.
    # Volatility = sqrt(252 x 0.49 x 4e-4 / 3) = sqrt(0.016464) = 0.1283121.
    # rho_AB, rho_BA, rho_BB are None (0 / 0); rho_AA = 1. Portfolio variance is not zero, so no
    # ZERO_VARIANCE.
    result = risk({A: 0.7, B: 0.3}, frame({A: scaled(0.01, U), B: [0.0, 0.0, 0.0, 0.0]}))
    assert result.correlations[A][B] is None
    assert result.correlations[B][A] is None
    assert result.correlations[B][B] is None
    assert result.correlations[A][A] == pytest.approx(1.0, abs=1e-9)
    assert result.covariance.loc[A, B] == pytest.approx(0.0, abs=1e-12)
    assert result.covariance.loc[B, B] == pytest.approx(0.0, abs=1e-12)
    assert result.covariance.loc[A, A] == pytest.approx(4e-4 / 3, abs=1e-12)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-12)
    assert result.volatility == pytest.approx(0.1283121, abs=1e-6)
    assert warning_codes(result) == [UNDEFINED_CORRELATION]
    message = warning(result, UNDEFINED_CORRELATION).message
    assert B in message and A not in message


def test_a_constant_nonzero_holding_is_also_zero_variance():
    # Same rule with returns that are constant but not zero (the naive variance of [0.003] * 3
    # is 2.8e-37, see above). A = [0.01, -0.01, 0], mean 0, var = (1e-4 + 1e-4 + 0) / 2 = 1e-4.
    # B = [0.003, 0.003, 0.003]. Weights 0.7 / 0.3.
    # w' S w = 0.49 x 1e-4 ; RC_A = 1, RC_B = 0.
    # Volatility = sqrt(252 x 0.49e-4) = sqrt(0.012348) = 0.1111216.
    result = risk({A: 0.7, B: 0.3}, frame({A: [0.01, -0.01, 0.0], B: [0.003, 0.003, 0.003]}))
    assert result.correlations[A][B] is None
    assert result.correlations[B][B] is None
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-12)
    assert result.volatility == pytest.approx(0.1111216, abs=1e-6)
    assert warning_codes(result) == [UNDEFINED_CORRELATION]


# --- invariants (Hypothesis) against an exact Fraction oracle --------------------------------


def exact_covariance(columns: list[list[float]]) -> list[list[Fraction]]:
    """Sample covariance (ddof=1) computed exactly from the float inputs."""
    data = [[Fraction(x) for x in col] for col in columns]
    n = len(data[0])
    means = [sum(col) / n for col in data]
    return [
        [
            sum((a - mi) * (b - mj) for a, b in zip(ci, cj, strict=True)) / (n - 1)
            for cj, mj in zip(data, means, strict=True)
        ]
        for ci, mi in zip(data, means, strict=True)
    ]


@st.composite
def portfolios(draw):
    k = draw(st.integers(1, 4))
    n = draw(st.integers(2, 30))
    tickers = [A, B, C, "DDD.DEMO"][:k]
    columns = [[draw(st.integers(-50, 50)) / 1000.0 for _ in range(n)] for _ in range(k)]
    raw = draw(st.lists(st.integers(0, 10), min_size=k, max_size=k).filter(lambda w: sum(w) > 0))
    weights = {t: r / sum(raw) for t, r in zip(tickers, raw, strict=True)}
    return tickers, columns, weights


@settings(max_examples=200, deadline=None)
@given(portfolios())
def test_invariants_hold_against_an_exact_oracle(case):
    tickers, columns, weights = case
    cov = exact_covariance(columns)
    w = [Fraction(weights[t]) for t in tickers]
    k = len(tickers)
    sigma_w = [sum(cov[i][j] * w[j] for j in range(k)) for i in range(k)]
    var_p = sum(w[i] * sigma_w[i] for i in range(k))
    assume(var_p > Fraction(1, 10**10))  # well away from zero; zero has its own tests

    result = risk(weights, frame(dict(zip(tickers, columns, strict=True))))

    # Covariance matches the exact sample covariance and is symmetric.
    for i, ti in enumerate(tickers):
        for j, tj in enumerate(tickers):
            assert result.covariance.loc[ti, tj] == pytest.approx(
                float(cov[i][j]), rel=1e-9, abs=1e-12
            )
    # Volatility identity: sqrt(w' S w) x sqrt(252) = std(r_p, ddof=1) x sqrt(252).
    assert result.volatility == pytest.approx(
        math.sqrt(float(var_p)) * math.sqrt(252), rel=1e-9, abs=1e-12
    )
    assert result.volatility >= 0.0
    # Volatility at most the weighted sum of individual volatilities.
    bound = sum(weights[t] * math.sqrt(float(cov[i][i])) for i, t in enumerate(tickers))
    assert result.volatility <= bound * math.sqrt(252) * (1 + 1e-9) + 1e-12
    # Sum of RC = 1, each RC_i = w_i (S w)_i / w' S w.
    assert sum(result.risk_contributions.values()) == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    for i, t in enumerate(tickers):
        assert result.risk_contributions[t] == pytest.approx(
            float(w[i] * sigma_w[i] / var_p), rel=1e-9, abs=1e-12
        )
    # Correlations: None exactly for constant columns, else within [-1, 1] and symmetric.
    for i, ti in enumerate(tickers):
        for j, tj in enumerate(tickers):
            rho = result.correlations[ti][tj]
            if len(set(columns[i])) == 1 or len(set(columns[j])) == 1:
                assert rho is None
            else:
                assert -1.0 - 1e-9 <= rho <= 1.0 + 1e-9
                assert rho == pytest.approx(result.correlations[tj][ti], rel=1e-9, abs=1e-12)


def test_volatility_matches_std_of_portfolio_returns_on_a_seeded_sample():
    # PLAN verification: matches std(r_p, ddof=1) x sqrt(252) within tolerance. 250 days of
    # seeded synthetic returns for three tickers; r_p computed directly, not from the covariance.
    rng = np.random.default_rng(20241009)
    data = rng.normal(0.0005, 0.015, size=(250, 3))
    returns = pd.DataFrame(data, columns=[A, B, C], index=pd.DatetimeIndex(S[1:251]))
    weights = {A: 0.5, B: 0.3, C: 0.2}
    r_p = data @ np.array([0.5, 0.3, 0.2])
    result = risk(weights, returns)
    assert result.volatility == pytest.approx(
        float(np.std(r_p, ddof=1)) * math.sqrt(252), rel=1e-9, abs=1e-12
    )
    assert sum(result.risk_contributions.values()) == pytest.approx(1.0, rel=1e-9, abs=1e-12)


# --- it accepts the risk-window frame from align(), gaps included ----------------------------


def series_from_returns(ticker: str, returns: list[float], missing=()) -> PriceSeries:
    """Prices on S[0..len(returns)] from 100, compounding `returns`; bars at `missing` dropped."""
    prices = [100.0]
    for r in returns:
        prices.append(prices[-1] * (1.0 + r))
    keep = [k for k in range(len(prices)) if k not in missing]
    index = pd.DatetimeIndex([S[k] for k in keep])
    values = [prices[k] for k in keep]
    return PriceSeries(
        ticker, "synthetic-test", pd.DataFrame({"close": values, "adj_close": values}, index=index)
    )


def test_risk_runs_on_the_align_output_including_dropped_gap_days():
    # 70 sessions of returns. B has no bar on S[30], so align() drops the returns dated S[30]
    # and S[31] and keeps 68 common rows (non-consecutive). risk() must use exactly those rows
    # (rule 3: the risk window may skip dropped days) and nothing filled.
    a = [0.01 if k % 2 else -0.008 for k in range(70)]
    b = [0.004 if k % 3 else -0.006 for k in range(70)]
    aligned = align(
        [series_from_returns(A, a), series_from_returns(B, b, missing=(30,))], S[0], S[70]
    )
    assert len(aligned.returns) == 68
    weights = {A: 0.6, B: 0.4}
    result = risk(weights, aligned.returns)
    r_p = aligned.returns.to_numpy() @ np.array([0.6, 0.4])
    assert result.volatility == pytest.approx(
        float(np.std(r_p, ddof=1)) * math.sqrt(252), rel=1e-9, abs=1e-12
    )


# --- inputs are not modified --------------------------------------------------------------


def test_inputs_are_not_modified():
    returns = frame({A: scaled(0.02, U), B: [0.0, -0.02, 0.02, 0.0]})
    weights = {A: 0.8, B: 0.2}
    returns_before, weights_before = returns.copy(deep=True), dict(weights)
    risk(weights, returns)
    pd.testing.assert_frame_equal(returns, returns_before)
    assert weights == weights_before


# --- refusals (error contract, Q4-Q6) -------------------------------------------------------


GOOD = {A: scaled(0.01, U), B: scaled(0.01, V)}


@pytest.mark.parametrize(
    ("weights", "pattern"),
    [
        ({A: math.nan, B: 0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: math.inf, B: 0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: 1.2, B: -0.2}, rf"{re.escape(B)}.*negative"),
        ({A: 0.5, B: 0.4}, "sum"),
        ({A: 0.5, B: 0.5 + 2e-9}, "sum"),
        ({A: 1.0}, re.escape(B)),
        ({A: 0.5, B: 0.25, C: 0.25}, re.escape(C)),
    ],
)
def test_bad_weights_are_refused(weights, pattern):
    with pytest.raises(ValueError, match=pattern):
        risk(weights, frame(GOOD))


def test_a_weight_sum_within_1e_9_is_accepted():
    # 0.5 + (0.5 + 5e-10) = 1 + 5e-10, inside the absolute tolerance; weights used as given.
    risk({A: 0.5, B: 0.5 + 5e-10}, frame(GOOD))


@pytest.mark.parametrize("rows", [0, 1])
def test_fewer_than_two_observations_are_refused(rows):
    returns = frame({A: [0.01], B: [0.03]}).iloc[:rows]
    with pytest.raises(ValueError, match="at least two"):
        risk({A: 0.5, B: 0.5}, returns)


def test_a_duplicate_date_is_refused():
    returns = frame(GOOD)
    returns.index = pd.DatetimeIndex([S[1], S[2], S[2], S[3]])
    with pytest.raises(ValueError, match=rf"duplicate.*{S[2].isoformat()}"):
        risk({A: 0.5, B: 0.5}, returns)


def test_a_nan_return_is_refused_naming_the_ticker_and_date():
    # pandas' DataFrame.cov() would silently use pairwise-complete rows here, so the A-B
    # covariance and the variances would come from different samples.
    returns = frame(GOOD)
    returns.loc[pd.Timestamp(S[3]), B] = math.nan
    with pytest.raises(ValueError, match=rf"{re.escape(B)}.*{S[3].isoformat()}"):
        risk({A: 0.5, B: 0.5}, returns)


@pytest.mark.parametrize("bad", [math.inf, -math.inf])
def test_an_infinite_return_is_refused(bad):
    returns = frame(GOOD)
    returns.loc[pd.Timestamp(S[2]), A] = bad
    with pytest.raises(ValueError, match=rf"{re.escape(A)}.*{S[2].isoformat()}.*non-finite"):
        risk({A: 0.5, B: 0.5}, returns)


def test_a_nonfinite_return_with_zero_weight_is_still_refused():
    returns = frame(GOOD)
    returns.loc[pd.Timestamp(S[2]), B] = math.nan
    with pytest.raises(ValueError, match=re.escape(B)):
        risk({A: 1.0, B: 0.0}, returns)


def test_a_covariance_that_overflows_float64_is_refused():
    # A = [1e200, -1e200]: mean 0, squared deviations 1e400 each, which overflow float64.
    # The variance does not exist as a float, so risk() must raise rather than return inf/NaN.
    with pytest.raises(ValueError, match="covariance"):
        risk({A: 1.0}, frame({A: [1e200, -1e200]}))


# --- stage 2 regression (approved by the user after the stage 2 review) ---------------------


def test_near_cancelling_holdings_give_exact_contributions_for_the_stored_floats():
    # Reviewer's case. 60 rows: u = [1, 1, -1, -1] x 15, v = [1, -1, 1, -1] x 15.
    #   A = 0.01 u + 1e-14 v ; B = -0.01 u ; weights 0.5 / 0.5.
    # Stored floats, exactly: with c = Fraction(float(0.01)) and
    #   epsilon = 5765 / 2^59 = 1.0000680839006293e-14,  A = c u + epsilon v and B = -c u.
    # Both patterns have mean 0, u . v = 0, v . v = 60, so:
    #   r_p = epsilon v / 2 (moves, so not ZERO_VARIANCE)
    #   w' S w = (epsilon / 2)^2 x 60 / 59 = 15 epsilon^2 / 59
    #   (S w)_A = cov(A, r_p) = (c u + epsilon v) . (epsilon v / 2) / 59 = 30 epsilon^2 / 59
    #   (S w)_B = cov(B, r_p) = -c u . (epsilon v / 2) / 59 = 0
    #   RC_A = 0.5 x (30/59) / (15/59) = 1 ; RC_B = 0 ; sum RC = 1, exactly.
    # Summing the +/-5e-17 cross terms c u_t (epsilon / 2) v_t in float64 leaves about 1e-31
    # against a true sum of 3e-27, which moved RC_A to 0.9999915.
    u = [1.0, 1.0, -1.0, -1.0] * 15
    v = [1.0, -1.0, 1.0, -1.0] * 15
    returns = pd.DataFrame(
        {A: [0.01 * x + 1e-14 * y for x, y in zip(u, v, strict=True)], B: [-0.01 * x for x in u]},
        index=pd.DatetimeIndex(S[1:61]),
    )
    result = risk({A: 0.5, B: 0.5}, returns)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-6)
    assert sum(result.risk_contributions.values()) == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.warnings == ()


def test_a_huge_but_representable_volatility_is_reported_not_refused():
    # A = [0, x], x = 2e153 (the stored float), one holding, weight 1. n = 2, mean x / 2,
    # deviations -x/2 and +x/2.
    #   daily variance = ((x/2)^2 + (x/2)^2) / (2 - 1) = x^2 / 2 = 2e306  (fits: max 1.797e308)
    #   252 x variance = 5.04e308, which does NOT fit in float64, but
    #   volatility = sqrt(252 x x^2 / 2) = x sqrt(126) = 2e153 x 11.2249722 = 2.2449944e154 (fits).
    #   One holding: RC_A = 1 ; rho_AA = 2e306 / (sqrt(2e306) sqrt(2e306)) = 1 ; no warnings.
    # Compared in units of 1e306 and 1e154, as Q9 does for tiny values, so abs=1e-6 is a
    # relative check (about 5e-7) instead of an absolute one on a 155-digit number.
    result = risk({A: 1.0}, frame({A: [0.0, 2e153]}))
    assert result.covariance.loc[A, A] / 1e306 == pytest.approx(2.0, abs=1e-6)
    assert result.volatility / 1e154 == pytest.approx(2.2449944, abs=1e-6)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.correlations[A][A] == pytest.approx(1.0, abs=1e-9)
    assert result.warnings == ()


def test_a_tiny_but_representable_volatility_is_reported_not_refused():
    # Weights A 1e-170, B 1.0 (float sum 1.0, within 1e-9). A = [0, 0.02], B = [0, 0].
    #   B is constant -> centred to exactly 0, UNDEFINED_CORRELATION names B.
    #   float r_p = [0, 1e-170 x 0.02] = [0, 2e-172]: moves, so not ZERO_VARIANCE.
    #   var_A = ((-0.01)^2 + 0.01^2) / (2 - 1) = 2e-4 ; (S w)_A = w_A var_A ; (S w)_B = 0.
    #   w' S w = w_A^2 var_A = 1e-340 x 2e-4 = 2e-344, below the smallest float64 (4.9e-324),
    #   but volatility = sqrt(252 x 2e-344) = 1e-170 x 0.02 x sqrt(126) = 2.2449944e-171 (fits).
    #   RC_A = w_A (w_A var_A) / (w_A^2 var_A) = 1 ; RC_B = 1.0 x 0 / ... = 0 ; sum = 1.
    result = risk({A: 1e-170, B: 1.0}, frame({A: [0.0, 0.02], B: [0.0, 0.0]}))
    assert result.volatility / 1e-171 == pytest.approx(2.2449944, abs=1e-6)
    assert result.risk_contributions[A] == pytest.approx(1.0, abs=1e-6)
    assert result.risk_contributions[B] == pytest.approx(0.0, abs=1e-6)
    assert sum(result.risk_contributions.values()) == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert result.correlations[B][B] is None
    assert warning_codes(result) == [UNDEFINED_CORRELATION]
    message = warning(result, UNDEFINED_CORRELATION).message
    assert B in message and A not in message
