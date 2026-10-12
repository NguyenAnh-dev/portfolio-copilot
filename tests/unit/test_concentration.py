"""Task 3.6 (stage 1): position concentration (PLAN section 6, "Position concentration" row,
the labeling rules, rule 8; task row 3.6).

Interface these tests encode (proposed, Q1-Q8; awaiting approval)
-----------------------------------------------------------------
    concentration(weights) -> Concentration                   # copilot.engine.concentration

* `weights`: mapping ticker -> weight, finite, non-negative, summing to 1 (tolerance 1e-9).
* `Concentration.largest_weight`: float, the largest single weight.
* `Concentration.top3_weight`: float, the sum of the three largest weights.
* `Concentration.hhi`: float, the Herfindahl-Hirschman index, sum of w_i^2.
* `Concentration.effective_positions`: float, 1 / HHI ("effective number of positions").

Proposed decisions (Q1-Q8; recorded as recommended, pending the user's approval)
---------------------------------------------------------------------------------
Q1 The input is a weights mapping only, as in `risk()`. It takes no returns, windows or Valuation,
   so the current portfolio (`{p.ticker: p.weight for p in valuation.positions}`) and any what-if
   scenario (Task 3.8) use the same function.
Q2 The result has exactly the four fields above. No ticker of the largest holding (ties make it
   ambiguous, and callers hold the weights), no warnings (the plan lists no concentration edge
   case), and no diversification score (PLAN: "There is no overall diversification score until one
   is defined and validated"). The "ETF overlap and sector exposure are not included" wording is a
   UI and assistant disclosure (Tasks 4.2, 5.x), not an engine output.
Q3 Top-3 is the sum of the three largest weights wherever they sit in the mapping. Ties at the
   boundary do not change the sum. With fewer than three holdings it is the sum of all of them
   (about 1), not None.
Q4 A zero weight is valid and changes nothing: HHI, effective positions, largest and top-3 are the
   same with or without it. "Effective positions" (1 / HHI) is a real-valued concentration
   measure, not a count of positive-weight holdings. The two agree only when the positive weights
   are equal (tests 1 and 3); otherwise the effective number is smaller than the count (test 8:
   3 positive weights, 1.2269939 effective positions). A zero weight adds nothing to HHI, so it
   adds nothing to the effective number either. No field reports a positive-position count.
Q5 Weights are validated as in `risk()`: finite, non-negative, |sum - 1| <= 1e-9 (absolute), plus
   non-empty. They are NOT renormalized and the outputs are NOT clamped, so a sum within tolerance
   but not exactly 1 shows through (test 11).
Q6 Plain float64 arithmetic is enough here. Weights are at most about 1, so squares cannot
   overflow, and the square of a tiny weight can underflow to 0 harmlessly because HHI >= 1/n. The
   exact-Fraction machinery of Task 3.5 is not needed. No claim beyond rule 8 tolerances is made.
Q7 Tolerances (PLAN rule 8): hand examples abs=1e-6, identities rel=1e-9 with abs=1e-12. One
   deliberate exception, test 11: its hand values are compared with an absolute-only tolerance of
   1e-12 (`pytest.approx(x, abs=1e-12)`, no relative term), tighter than rule 8, because the
   effect it pins (the 5e-10 weight-sum excess) is smaller than 1e-6. Retained as proposed. No
   float is compared for exact equality.
Q8 Every refusal is a plain `ValueError`. Checks, first failure raised, message must contain:
   1. empty mapping ("at least one");
   2. a non-finite weight (ticker, "non-finite"), over all weights;
   3. a negative weight (ticker, "negative"), over all weights;
   4. |sum - 1| > 1e-9, including a sum that overflows float64 ("sum").

Out of scope here: the benchmark (Task 3.7), reallocation weights (Task 3.8), and the context and
hash assembly (Task 3.9). Rules 1-5 (returns, windows, coverage, valuation session) do not apply:
this function sees weights only.

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
    HHI = sum of w_i^2        effective positions = 1 / HHI
    largest = max w_i         top-3 = sum of the three largest w_i
Textbook bounds, with n holdings, ASSUMING the weights sum exactly to 1:
    1/n <= HHI <= 1      1 <= effective positions <= n      largest^2 <= HHI <= largest
(HHI <= largest because sum w_i^2 <= max w x sum w_i = max w, which uses sum w_i = 1.)
Valid input only has to sum to 1 within 1e-9 (Q5), and the weights are not renormalized, so the
bounds can be exceeded by a tiny amount (test 11 has HHI above 0.5 by 5e-10). The Hypothesis test
therefore checks each bound with 1e-9 of slack, not as an exact inequality.
"""

import dataclasses
import math
import re
from datetime import date
from fractions import Fraction

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copilot.domain import Holding
from copilot.engine.concentration import concentration
from copilot.engine.valuation import valuation
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C, D, E = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO", "DDD.DEMO", "EEE.DEMO"


def assert_concentration(result, *, largest, top3, hhi, effective):
    """Hand-computed expectations, rule 8: abs=1e-6."""
    assert result.largest_weight == pytest.approx(largest, abs=1e-6)
    assert result.top3_weight == pytest.approx(top3, abs=1e-6)
    assert result.hhi == pytest.approx(hhi, abs=1e-6)
    assert result.effective_positions == pytest.approx(effective, abs=1e-6)


# --- the plan's examples ---------------------------------------------------------------------


def test_four_equal_weights_give_hhi_025_and_four_effective_positions():
    # PLAN: equal weights across 4 positions -> HHI 0.25, N = 4.
    # HHI = 4 x 0.25^2 = 4 x 0.0625 = 0.25. N = 1 / 0.25 = 4. Largest 0.25.
    # Top-3 = 3 x 0.25 = 0.75 (the fourth is left out).
    result = concentration({A: 0.25, B: 0.25, C: 0.25, D: 0.25})
    assert_concentration(result, largest=0.25, top3=0.75, hhi=0.25, effective=4.0)


def test_a_single_holding_gives_hhi_1():
    # PLAN: a single holding gives HHI = 1. HHI = 1^2 = 1. N = 1 / 1 = 1. Largest 1.
    # Top-3 of one position is that position: 1 (Q3).
    result = concentration({A: 1.0})
    assert_concentration(result, largest=1.0, top3=1.0, hhi=1.0, effective=1.0)


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 7, 10])
def test_equal_weights_give_effective_positions_equal_to_the_count(n):
    # PLAN: equal weights give N = n. w = 1/n each: HHI = n x (1/n)^2 = 1/n, N = 1 / (1/n) = n.
    # Largest = 1/n. Top-3 = min(3, n) x (1/n): n=1 1 ; n=2 1 ; n=3 1 ; n=4 0.75 ; n=5 0.6 ;
    # n=7 3/7 = 0.4285714 ; n=10 0.3.
    tickers = [f"T{i}.DEMO" for i in range(n)]
    result = concentration({t: 1.0 / n for t in tickers})
    assert result.effective_positions == pytest.approx(float(n), rel=1e-9, abs=1e-12)
    assert result.hhi == pytest.approx(1.0 / n, rel=1e-9, abs=1e-12)
    assert result.largest_weight == pytest.approx(1.0 / n, rel=1e-9, abs=1e-12)
    assert result.top3_weight == pytest.approx(min(3, n) / n, rel=1e-9, abs=1e-12)


# --- hand-computed unequal portfolios --------------------------------------------------------


def test_three_unequal_weights():
    # w = 0.5, 0.3, 0.2. Squares: 0.25 + 0.09 + 0.04 = 0.38 = HHI.
    # N = 1 / 0.38 = 2.6315789. Largest 0.5. Top-3 = all three = 1.0.
    result = concentration({A: 0.5, B: 0.3, C: 0.2})
    assert_concentration(result, largest=0.5, top3=1.0, hhi=0.38, effective=2.6315789)


def test_top_three_are_the_largest_weights_wherever_they_sit_in_the_mapping():
    # w = A 0.1, B 0.4, C 0.1, D 0.25, E 0.15 (sum 1.0), largest weights in positions 2, 4, 5.
    # Squares: 0.01 + 0.16 + 0.01 + 0.0625 + 0.0225 = 0.265 = HHI. N = 1 / 0.265 = 3.7735849.
    # Largest = 0.4. Top-3 = 0.4 + 0.25 + 0.15 = 0.8.
    # (The first three in mapping order, 0.1 + 0.4 + 0.1 = 0.6, would fail.)
    result = concentration({A: 0.1, B: 0.4, C: 0.1, D: 0.25, E: 0.15})
    assert_concentration(result, largest=0.4, top3=0.8, hhi=0.265, effective=3.7735849)


def test_four_holdings_top_three_leaves_out_the_smallest():
    # w = 0.4, 0.3, 0.2, 0.1. Squares: 0.16 + 0.09 + 0.04 + 0.01 = 0.30 = HHI.
    # N = 1 / 0.30 = 3.3333333. Largest 0.4. Top-3 = 0.4 + 0.3 + 0.2 = 0.9.
    result = concentration({A: 0.4, B: 0.3, C: 0.2, D: 0.1})
    assert_concentration(result, largest=0.4, top3=0.9, hhi=0.30, effective=3.3333333)


def test_ties_at_the_top_three_boundary_do_not_change_the_sum():
    # w = A 0.3, B 0.2, C 0.2, D 0.2, E 0.1 (sum 1.0). Three holdings tie at 0.2 for the last two
    # places in the top three. Top-3 = 0.3 + 0.2 + 0.2 = 0.7 whichever two are taken.
    # Squares: 0.09 + 0.04 + 0.04 + 0.04 + 0.01 = 0.22 = HHI. N = 1 / 0.22 = 4.5454545.
    result = concentration({A: 0.3, B: 0.2, C: 0.2, D: 0.2, E: 0.1})
    assert_concentration(result, largest=0.3, top3=0.7, hhi=0.22, effective=4.5454545)


def test_three_positions_can_be_only_about_one_effective_position():
    # The plan's point that position count is not diversification: w = 0.9, 0.05, 0.05.
    # Squares: 0.81 + 0.0025 + 0.0025 = 0.815 = HHI. N = 1 / 0.815 = 1.2269939 (not 3).
    # Largest 0.9. Top-3 = all three = 1.0.
    result = concentration({A: 0.9, B: 0.05, C: 0.05})
    assert_concentration(result, largest=0.9, top3=1.0, hhi=0.815, effective=1.2269939)


def test_fewer_than_three_holdings_top_three_is_the_whole_portfolio():
    # w = 0.7, 0.3. Top-3 = 0.7 + 0.3 = 1.0 (Q3: the sum of all, not None).
    # Squares: 0.49 + 0.09 = 0.58 = HHI. N = 1 / 0.58 = 1.7241379. Largest 0.7.
    result = concentration({A: 0.7, B: 0.3})
    assert_concentration(result, largest=0.7, top3=1.0, hhi=0.58, effective=1.7241379)


def test_the_order_of_the_mapping_does_not_matter():
    # The five-holding case above with the mapping reversed: the same four numbers.
    forward = concentration({A: 0.1, B: 0.4, C: 0.1, D: 0.25, E: 0.15})
    backward = concentration({E: 0.15, D: 0.25, C: 0.1, B: 0.4, A: 0.1})
    assert backward.largest_weight == pytest.approx(forward.largest_weight, rel=1e-9, abs=1e-12)
    assert backward.top3_weight == pytest.approx(forward.top3_weight, rel=1e-9, abs=1e-12)
    assert backward.hhi == pytest.approx(forward.hhi, rel=1e-9, abs=1e-12)
    assert backward.effective_positions == pytest.approx(
        forward.effective_positions, rel=1e-9, abs=1e-12
    )


# --- edge cases ------------------------------------------------------------------------------


def test_a_zero_weight_holding_adds_nothing_to_the_effective_number_of_positions():
    # Q4: w = 0.5, 0.5, 0.0. Squares: 0.25 + 0.25 + 0 = 0.5 = HHI. N = 1 / 0.5 = 2, the same as
    # without the zero-weight holding. Here N also equals the count of positive weights (2), but
    # only because those weights are equal; N is 1 / HHI, not a count (see test 8).
    # Largest 0.5. Top-3 = 0.5 + 0.5 + 0.0 = 1.0.
    result = concentration({A: 0.5, B: 0.5, C: 0.0})
    assert_concentration(result, largest=0.5, top3=1.0, hhi=0.5, effective=2.0)


def test_a_weight_sum_within_tolerance_shows_through_and_is_not_renormalized():
    # Q5 and Q7. w = 0.5 and 0.5 + 5e-10: the sum is 1 + 5e-10, inside the 1e-9 tolerance.
    # As given: HHI = 0.25 + (0.5 + 5e-10)^2 = 0.25 + 0.25 + 5e-10 + 2.5e-19 = 0.5000000005.
    # N = 1 / 0.5000000005 = 2 / 1.000000001 = 1.999999998. Largest = 0.5000000005.
    # Top-3 = 0.5 + 0.5000000005 = 1.0000000005 (not clamped to 1).
    # Renormalizing (dividing by the sum 1 + 5e-10) would give weights 0.5 - 2.5e-10 and
    # 0.5 + 2.5e-10, so: largest 0.50000000025, HHI 0.5 (+ 1.25e-19), N 2, top-3 1. Each of
    # these is more than 1e-12 away from the as-given value asserted below (largest differs by
    # 2.5e-10, HHI by 5e-10, N by 2e-9, top-3 by 5e-10).
    result = concentration({A: 0.5, B: 0.5 + 5e-10})
    assert result.hhi == pytest.approx(0.5000000005, abs=1e-12)
    assert result.effective_positions == pytest.approx(1.999999998, abs=1e-12)
    assert result.largest_weight == pytest.approx(0.5000000005, abs=1e-12)
    assert result.top3_weight == pytest.approx(1.0000000005, abs=1e-12)


def test_the_result_has_exactly_the_four_documented_fields_and_no_score():
    # Q2 and the PLAN labeling rule: no diversification score, no ticker, no warnings.
    result = concentration({A: 0.6, B: 0.4})
    names = {field.name for field in dataclasses.fields(result)}
    assert names == {"largest_weight", "top3_weight", "hhi", "effective_positions"}
    for name in names:
        assert isinstance(getattr(result, name), float)
        assert math.isfinite(getattr(result, name))


# --- it accepts the weights valuation() produces ---------------------------------------------


def test_it_accepts_the_weights_from_valuation():
    # 10 x AAA at 40 = 400 ; 20 x BBB at 10 = 200 ; 4 x CCC at 100 = 400 ; total 1000.
    # Weights 0.4, 0.2, 0.4 (as float64 results of exact division). Squares:
    # 0.16 + 0.04 + 0.16 = 0.36 = HHI. N = 1 / 0.36 = 2.7777778. Largest 0.4. Top-3 = 1.0.
    def priced(ticker: str, close: float) -> PriceSeries:
        frame = pd.DataFrame(
            {"close": [close], "adj_close": [close]}, index=pd.DatetimeIndex([pd.Timestamp(S[1])])
        )
        return PriceSeries(ticker, "synthetic-test", frame)

    holdings = [
        Holding(ticker=A, shares=10),
        Holding(ticker=B, shares=20),
        Holding(ticker=C, shares=4),
    ]
    series = [priced(A, 40.0), priced(B, 10.0), priced(C, 100.0)]
    valued = valuation(holdings, series, S[1])
    result = concentration({p.ticker: p.weight for p in valued.positions})
    assert_concentration(result, largest=0.4, top3=1.0, hhi=0.36, effective=2.7777778)


# --- invariants (Hypothesis) against an exact Fraction oracle --------------------------------


@st.composite
def weight_maps(draw):
    k = draw(st.integers(1, 8))
    raw = draw(st.lists(st.integers(0, 10), min_size=k, max_size=k).filter(lambda r: sum(r) > 0))
    return {f"T{i}.DEMO": r / sum(raw) for i, r in enumerate(raw)}


@settings(max_examples=200, deadline=None)
@given(weight_maps())
def test_invariants_hold_against_an_exact_oracle(weights):
    n = len(weights)
    exact = sorted((Fraction(w) for w in weights.values()), reverse=True)
    hhi = sum(w * w for w in exact)
    result = concentration(weights)

    # The four outputs match the exact values computed from the stored floats.
    assert result.hhi == pytest.approx(float(hhi), rel=1e-9, abs=1e-12)
    assert result.effective_positions == pytest.approx(float(1 / hhi), rel=1e-9, abs=1e-12)
    assert result.largest_weight == pytest.approx(float(exact[0]), rel=1e-9, abs=1e-12)
    assert result.top3_weight == pytest.approx(float(sum(exact[:3])), rel=1e-9, abs=1e-12)

    # Bounds, with the 1e-9 weight-sum tolerance as slack.
    slack = 1e-9
    assert 1.0 / n - slack <= result.hhi <= 1.0 + slack
    assert 1.0 - slack <= result.effective_positions <= n + slack
    assert result.largest_weight**2 <= result.hhi + slack
    assert result.hhi <= result.largest_weight + slack
    assert result.largest_weight <= result.top3_weight + slack
    assert result.top3_weight <= 1.0 + slack
    # N is the reciprocal of HHI.
    assert result.effective_positions * result.hhi == pytest.approx(1.0, rel=1e-9, abs=1e-12)


@settings(max_examples=100, deadline=None)
@given(weight_maps())
def test_adding_a_zero_weight_holding_changes_nothing(weights):
    # Q4 as a property.
    before = concentration(weights)
    after = concentration({**weights, "ZERO.DEMO": 0.0})
    assert after.hhi == pytest.approx(before.hhi, rel=1e-9, abs=1e-12)
    assert after.effective_positions == pytest.approx(
        before.effective_positions, rel=1e-9, abs=1e-12
    )
    assert after.largest_weight == pytest.approx(before.largest_weight, rel=1e-9, abs=1e-12)
    assert after.top3_weight == pytest.approx(before.top3_weight, rel=1e-9, abs=1e-12)


# --- inputs are not modified -----------------------------------------------------------------


def test_the_weights_are_not_modified():
    weights = {A: 0.1, B: 0.4, C: 0.1, D: 0.25, E: 0.15}
    before = dict(weights)
    concentration(weights)
    assert weights == before
    assert list(weights) == list(before)


# --- refusals (error contract, Q5 and Q8) ----------------------------------------------------


def test_an_empty_mapping_is_refused():
    with pytest.raises(ValueError, match="at least one"):
        concentration({})


@pytest.mark.parametrize(
    ("weights", "pattern"),
    [
        ({A: math.nan, B: 0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: math.inf, B: 0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: -math.inf, B: 0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: 1.2, B: -0.2}, rf"{re.escape(B)}.*negative"),
        # Check order: non-finite is reported before negative, negative before the sum.
        ({A: math.nan, B: -0.5}, rf"{re.escape(A)}.*non-finite"),
        ({A: -0.5, B: 0.4}, rf"{re.escape(A)}.*negative"),
        ({A: 0.5, B: 0.4}, "sum"),
        ({A: 0.5, B: 0.5 + 2e-9}, "sum"),
        ({A: 0.0, B: 0.0}, "sum"),
        # Finite weights whose sum overflows float64 are still a ValueError about the sum.
        ({A: 1e308, B: 1e308}, "sum"),
    ],
)
def test_bad_weights_are_refused(weights, pattern):
    with pytest.raises(ValueError, match=pattern):
        concentration(weights)


def test_a_weight_sum_within_1e_9_is_accepted():
    # 0.5 + (0.5 + 5e-10) = 1 + 5e-10, inside the absolute tolerance (Q5).
    concentration({A: 0.5, B: 0.5 + 5e-10})
