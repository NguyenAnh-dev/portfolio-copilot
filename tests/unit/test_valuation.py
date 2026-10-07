"""Task 3.3 (stage 1): market value and weights at the valuation session (PLAN section 6, rules 5-7
and the "Market value, weights" metric row).

Formula under test
------------------
    value_i = shares_i x raw close_i on the valuation session   (rule 6: raw close, not adj_close)
    total   = sum(value_i)
    w_i     = value_i / total                                   (so the weights sum to 1)

How the numbers are built, so every expectation can be checked with a calculator
---------------------------------------------------------------------------------
* `S` is the list of XNYS sessions of 2024; tests refer to sessions by position ("S[5]").
* A synthetic series has a hand-picked raw `close` on each listed session. Its `adj_close` is the
  close times a per-ticker ratio (A 0.5, B 0.8, C 0.9, others 0.9) so it never equals the raw close.
  Using the wrong column therefore changes both the values and the weights.
* Shares are exact `Decimal`s (via `Holding`); prices are float64. Hand examples use abs=1e-6 and
  identities use rel=1e-9, abs=1e-12 (PLAN section 6, rule 8). Dates and tickers are exact.

Interface these tests encode (assumptions - the approval of this file approves them)
-------------------------------------------------------------------------------------
    copilot.engine.valuation.valuation(holdings, series, session) -> Valuation

* `holdings`: a sequence of `copilot.domain.Holding`. `series`: a sequence of `PriceSeries` that
  may include tickers that are not held (a benchmark, a reallocation buy ticker). Those extras are
  never valued, never appear in the result, and cannot make the call fail for lack of a price.
* Duplicates are rejected everywhere, extras included: two series with the same ticker raise
  `ValueError` whether or not that ticker is held, matching `align`, `performance_window` and
  `valuation_session` (Task 3.2), because "which of the two prices?" has no safe answer. Only the
  *absence* of an unheld ticker's price is ignored, not a conflict in the input.
* `session`: the valuation session as a `date`, chosen by the caller (normally from
  `valuation_session()`, which also owns the "completed session" and 5-session rules and their
  warnings). `valuation()` prices every holding on exactly that session and does not re-check it:
  a date with no bar, including a weekend, is simply "no price" and raises `DataUnavailable`.
* `Valuation`: `session` (a `date`), `total_value` (float) and `positions`, a TUPLE in HOLDING
  order, each with `ticker`, `shares` (the holding's Decimal, unchanged), `price` (raw close),
  `value`, `weight` (floats).
* Errors: a held ticker with no series, or no bar on `session`, raises `DataUnavailable`
  (DATA_UNAVAILABLE) naming the ticker and the date. Nothing is carried forward, filled or
  substituted (rule 7). Empty holdings, duplicate held tickers, and duplicate series tickers are
  caller mistakes and raise `ValueError`; the message names the duplicated ticker, or says that
  holdings are required.
* Out of scope here: hashes, `AnalysisContext` and the result envelope (Task 3.9), warnings from
  the valuation-session choice (`valuation_session`, Task 3.2), and mapping an empty portfolio to
  the tool code NO_HOLDINGS (Task 5.1).

Invariants (PLAN section 9) are checked with Hypothesis, derandomized so the offline suite is
reproducible: weights sum to 1 and lie in (0, 1]; values, total and weights equal an exact
`Fraction` calculation; scaling every share count by k leaves weights unchanged and scales the
total by k; listing the holdings in another order changes only the order of the positions. A
seeded NumPy loop with the same exact oracle is kept as a plain regression check.
"""

import copy
import json
import math
import subprocess
import sys
from datetime import date
from decimal import Decimal
from fractions import Fraction
from string import ascii_uppercase

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copilot.domain import Holding
from copilot.engine.alignment import DataUnavailable
from copilot.engine.valuation import valuation
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO"
ADJ_RATIO = {A: 0.5, B: 0.8, C: 0.9}


def make_series(ticker: str, closes: dict[int, float]) -> PriceSeries:
    """One bar per listed session position, with the given raw close and a different adj_close."""
    positions = sorted(closes)
    ratio = ADJ_RATIO.get(ticker, 0.9)
    frame = pd.DataFrame(
        {
            "close": [closes[k] for k in positions],
            "adj_close": [closes[k] * ratio for k in positions],
        },
        index=pd.DatetimeIndex([pd.Timestamp(S[k]) for k in positions]),
    )
    return PriceSeries(ticker, "synthetic-test", frame)


def holding(ticker: str, shares: str | int | Decimal) -> Holding:
    return Holding(ticker=ticker, shares=shares)


def by_ticker(result) -> dict:
    return {p.ticker: p for p in result.positions}


def assert_result_shape(result, session: date, tickers: list[str]) -> None:
    """The documented result types: a date, a float total, and a tuple of typed positions."""
    assert type(result.session) is date
    assert result.session == session
    assert isinstance(result.total_value, float)
    assert isinstance(result.positions, tuple)
    assert [p.ticker for p in result.positions] == tickers
    for p in result.positions:
        assert type(p.shares) is Decimal
        assert isinstance(p.price, float)
        assert isinstance(p.value, float)
        assert isinstance(p.weight, float)


def assert_matches_exact_arithmetic(result, tickers, shares, prices) -> None:
    """Values, total and weights equal shares x price computed exactly with Fractions."""
    exact = [Fraction(s) * Fraction(p) for s, p in zip(shares, prices, strict=True)]
    exact_total = sum(exact)
    assert [p.ticker for p in result.positions] == tickers
    assert [p.shares for p in result.positions] == shares
    assert [p.price for p in result.positions] == pytest.approx(prices, rel=1e-9, abs=1e-12)
    assert [p.value for p in result.positions] == pytest.approx(
        [float(v) for v in exact], rel=1e-9, abs=1e-12
    )
    assert result.total_value == pytest.approx(float(exact_total), rel=1e-9, abs=1e-12)
    assert [p.weight for p in result.positions] == pytest.approx(
        [float(v / exact_total) for v in exact], rel=1e-9, abs=1e-12
    )
    assert sum(p.weight for p in result.positions) == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert all(0.0 < p.weight <= 1.0 for p in result.positions)


# --- hand examples ----------------------------------------------------------------------------


def test_two_holding_hand_example():
    # AAA: 10 shares x 40.00 = 400.00      BBB: 5 shares x 120.00 = 600.00
    # total = 400 + 600 = 1000.00          weights: 400 / 1000 = 0.4, 600 / 1000 = 0.6
    holdings = [holding(A, "10"), holding(B, "5")]
    series = [make_series(A, {5: 40.0}), make_series(B, {5: 120.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [A, B])
    assert result.total_value == pytest.approx(1000.0, abs=1e-6)
    assert [p.shares for p in result.positions] == [Decimal("10"), Decimal("5")]
    assert [p.price for p in result.positions] == pytest.approx([40.0, 120.0], abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx([400.0, 600.0], abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([0.4, 0.6], abs=1e-6)
    assert sum(p.weight for p in result.positions) == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_fractional_shares_with_three_holdings():
    # AAA: 2.5 shares x 80.00 = 200.00     BBB: 0.25 shares x 160.00 = 40.00
    # CCC: 13 shares x 20.00 = 260.00      total = 200 + 40 + 260 = 500.00
    # weights: 200 / 500 = 0.40, 40 / 500 = 0.08, 260 / 500 = 0.52
    holdings = [holding(A, "2.5"), holding(B, "0.25"), holding(C, 13)]
    series = [make_series(A, {5: 80.0}), make_series(B, {5: 160.0}), make_series(C, {5: 20.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [A, B, C])
    assert result.total_value == pytest.approx(500.0, abs=1e-6)
    assert [p.price for p in result.positions] == pytest.approx([80.0, 160.0, 20.0], abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx([200.0, 40.0, 260.0], abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([0.40, 0.08, 0.52], abs=1e-6)
    assert [p.shares for p in result.positions] == [Decimal("2.5"), Decimal("0.25"), Decimal(13)]
    assert sum(p.weight for p in result.positions) == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_six_decimal_shares_are_not_rounded():
    # AAA: 1234.567891 shares x 10.00 = 12345.67891   (all six decimals matter: dropping any
    #      digit after the 4th would give 12345.67 or 12345.678)
    # BBB: 100 shares x 50.00 = 5000.00
    # total = 12345.67891 + 5000 = 17345.67891
    # weights: 12345.67891 / 17345.67891 = 0.71174377...,  5000 / 17345.67891 = 0.28825623...
    holdings = [holding(A, "1234.567891"), holding(B, "100")]
    series = [make_series(A, {5: 10.0}), make_series(B, {5: 50.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [A, B])
    assert result.positions[0].shares == Decimal("1234.567891")
    assert [p.price for p in result.positions] == pytest.approx([10.0, 50.0], abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx([12345.67891, 5000.0], abs=1e-6)
    assert result.total_value == pytest.approx(17345.67891, abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx(
        [0.7117437705, 0.2882562295], abs=1e-6
    )


def test_single_holding_has_weight_one():
    # 3 shares x 12.50 = 37.50; total = 37.50; weight = 37.50 / 37.50 = 1
    result = valuation([holding(A, "3")], [make_series(A, {5: 12.5})], S[5])

    assert_result_shape(result, S[5], [A])
    assert [p.price for p in result.positions] == pytest.approx([12.5], abs=1e-6)
    assert result.total_value == pytest.approx(37.5, abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx([37.5], abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([1.0], rel=1e-9, abs=1e-12)


def test_uses_raw_close_not_adjusted_close():
    # AAA: raw close 200.00, adj_close 100.00 (ratio 0.5)   BBB: raw close 100.00, adj_close 80.00
    # Raw:      3 x 200 = 600,  2 x 100 = 200  -> total 800   -> weights 0.75, 0.25
    # Adjusted (wrong): 3 x 100 = 300, 2 x 80 = 160 -> total 460 -> weights 0.652..., 0.347...
    holdings = [holding(A, "3"), holding(B, "2")]
    series = [make_series(A, {5: 200.0}), make_series(B, {5: 100.0})]
    assert series[0].to_frame().loc[pd.Timestamp(S[5]), "adj_close"] == pytest.approx(100.0)

    result = valuation(holdings, series, S[5])

    assert [p.price for p in result.positions] == pytest.approx([200.0, 100.0], abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx([600.0, 200.0], abs=1e-6)
    assert result.total_value == pytest.approx(800.0, abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([0.75, 0.25], abs=1e-6)


# --- the valuation session is the one requested ------------------------------------------------


@pytest.mark.parametrize(
    ("position", "expected_prices", "expected_values", "expected_total", "expected_weights"),
    [
        # Closes: AAA {S[4]: 38, S[5]: 40, S[6]: 90}   BBB {S[4]: 130, S[5]: 120, S[6]: 10}
        # Holdings: AAA 10 shares, BBB 5 shares.
        # S[4]: 10 x 38 = 380, 5 x 130 = 650, total 1030
        #       -> 380 / 1030 = 0.3689320, 650 / 1030 = 0.6310680
        (4, [38.0, 130.0], [380.0, 650.0], 1030.0, [0.3689320, 0.6310680]),
        # S[5]: 10 x 40 = 400, 5 x 120 = 600, total 1000 -> 0.4, 0.6
        (5, [40.0, 120.0], [400.0, 600.0], 1000.0, [0.4, 0.6]),
        # S[6]: 10 x 90 = 900, 5 x 10 = 50, total 950 -> 900/950 = 0.9473684, 50/950 = 0.0526316
        (6, [90.0, 10.0], [900.0, 50.0], 950.0, [0.9473684, 0.0526316]),
    ],
)
def test_values_every_holding_at_the_requested_session(
    position, expected_prices, expected_values, expected_total, expected_weights
):
    # The series have bars before and after the requested session. Picking the latest bar, the
    # first bar, or the neighbouring session would each give a different set of numbers above.
    series = [
        make_series(A, {4: 38.0, 5: 40.0, 6: 90.0}),
        make_series(B, {4: 130.0, 5: 120.0, 6: 10.0}),
    ]

    result = valuation([holding(A, "10"), holding(B, "5")], series, S[position])

    assert_result_shape(result, S[position], [A, B])
    assert [p.price for p in result.positions] == pytest.approx(expected_prices, abs=1e-6)
    assert result.total_value == pytest.approx(expected_total, abs=1e-6)
    assert [p.value for p in result.positions] == pytest.approx(expected_values, abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx(expected_weights, abs=1e-6)


def test_positions_follow_holding_order_not_series_or_alphabetical_order():
    # Case 1 numbers with the holdings listed BBB first: BBB 5 x 120 = 600 (0.6), AAA 10 x 40 = 400
    # (0.4). The series are passed AAA first, so a result in series order would be wrong.
    holdings = [holding(B, "5"), holding(A, "10")]
    series = [make_series(A, {5: 40.0}), make_series(B, {5: 120.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [B, A])
    assert [p.shares for p in result.positions] == [Decimal("5"), Decimal("10")]
    assert [p.value for p in result.positions] == pytest.approx([600.0, 400.0], abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([0.6, 0.4], abs=1e-6)


def test_series_for_tickers_that_are_not_held_are_ignored():
    # CCC (e.g. a benchmark) is passed but not held, and has no bar on S[5] at all. Only AAA and
    # BBB are valued, so the total is 400 + 600 = 1000 and CCC takes no weight and causes no error.
    holdings = [holding(A, "10"), holding(B, "5")]
    series = [make_series(A, {5: 40.0}), make_series(B, {5: 120.0}), make_series(C, {9: 77.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [A, B])
    assert C not in by_ticker(result)
    assert result.total_value == pytest.approx(1000.0, abs=1e-6)
    assert [p.weight for p in result.positions] == pytest.approx([0.4, 0.6], abs=1e-6)


# --- missing data is never filled (rules 5 and 7, AGENTS data integrity) -----------------------


@pytest.mark.parametrize(
    "bbb_closes",
    [
        pytest.param({4: 130.0, 6: 10.0}, id="gap-on-the-session"),  # bars before and after S[5]
        pytest.param({3: 125.0, 4: 130.0}, id="series-ends-before-the-session"),
        pytest.param({6: 10.0, 7: 11.0}, id="series-starts-after-the-session"),
    ],
)
def test_held_ticker_without_a_bar_on_the_session_is_data_unavailable(bbb_closes):
    # AAA is priced on S[5]; BBB is not. The nearby BBB prices (130 / 125 / 10) must not be used as
    # a stand-in, so there is no result and the error names BBB, the date, and nothing else.
    holdings = [holding(A, "10"), holding(B, "5")]
    series = [make_series(A, {5: 40.0}), make_series(B, bbb_closes)]

    with pytest.raises(DataUnavailable) as raised:
        valuation(holdings, series, S[5])

    assert raised.value.code == "DATA_UNAVAILABLE"
    assert B in str(raised.value)
    assert S[5].isoformat() in str(raised.value)
    assert A not in str(raised.value)


def test_held_ticker_with_no_series_is_data_unavailable():
    # BBB is held but no series was supplied. No proxy is substituted and AAA alone is not
    # presented as the whole portfolio.
    holdings = [holding(A, "10"), holding(B, "5")]

    with pytest.raises(DataUnavailable) as raised:
        valuation(holdings, [make_series(A, {5: 40.0})], S[5])

    assert raised.value.code == "DATA_UNAVAILABLE"
    assert B in str(raised.value)
    assert A not in str(raised.value)


def test_a_date_that_is_not_a_session_has_no_price_and_is_data_unavailable():
    # 2024-01-06 is a Saturday. A PriceSeries cannot hold a bar on it, so nothing is priced there.
    # valuation() does not validate the session itself; "no bar" is all it can know.
    saturday = date(2024, 1, 6)
    assert saturday not in S
    series = [make_series(A, {5: 40.0}), make_series(B, {5: 120.0})]

    with pytest.raises(DataUnavailable) as raised:
        valuation([holding(A, "10"), holding(B, "5")], series, saturday)

    assert raised.value.code == "DATA_UNAVAILABLE"
    assert saturday.isoformat() in str(raised.value)


def test_missing_series_error_names_every_missing_ticker_and_the_date():
    # Neither AAA nor BBB has a series. Both are named, with the session date, and nothing is
    # valued, so an empty `series` is the same as every holding lacking a price.
    holdings = [holding(A, "10"), holding(B, "5")]

    for series in ([], [make_series(C, {5: 77.0})]):
        with pytest.raises(DataUnavailable) as raised:
            valuation(holdings, series, S[5])

        assert raised.value.code == "DATA_UNAVAILABLE"
        assert A in str(raised.value)
        assert B in str(raised.value)
        assert S[5].isoformat() in str(raised.value)


def test_missing_series_error_includes_the_date():
    # BBB is held but has no series at all (no bar to be missing); the date is still reported.
    with pytest.raises(DataUnavailable) as raised:
        valuation([holding(A, "10"), holding(B, "5")], [make_series(A, {5: 40.0})], S[5])

    assert B in str(raised.value)
    assert S[5].isoformat() in str(raised.value)


def test_shares_keep_their_decimal_representation():
    # "2.500000" == Decimal("2.5") numerically, so equality alone would not notice trailing zeros
    # being dropped. The entered text survives: 2.500000 shares x 40.00 = 100.00, weight 1.
    result = valuation([holding(A, "2.500000")], [make_series(A, {5: 40.0})], S[5])

    assert str(result.positions[0].shares) == "2.500000"
    assert result.positions[0].shares == Decimal("2.5")
    assert result.total_value == pytest.approx(100.0, abs=1e-6)
    assert result.positions[0].weight == pytest.approx(1.0, rel=1e-9, abs=1e-12)


# --- caller mistakes --------------------------------------------------------------------------


def test_empty_holdings_are_rejected():
    with pytest.raises(ValueError, match="(?i)holding"):
        valuation([], [make_series(A, {5: 40.0})], S[5])


def test_duplicate_held_tickers_are_rejected():
    holdings = [holding(A, "10"), holding(A, "5")]
    with pytest.raises(ValueError, match=A):
        valuation(holdings, [make_series(A, {5: 40.0})], S[5])


@pytest.mark.parametrize(
    "duplicated",
    [
        pytest.param(A, id="held-ticker"),
        pytest.param(C, id="extra-ticker-that-is-not-held"),
    ],
)
def test_duplicate_series_tickers_are_rejected_even_when_the_ticker_is_not_held(duplicated):
    # Two different price histories for one ticker are ambiguous input, whether or not the ticker
    # is held. This matches align, performance_window and valuation_session (Task 3.2).
    series = [make_series(A, {5: 40.0}), make_series(C, {5: 77.0})]
    series.append(make_series(duplicated, {5: 41.0}))  # a second AAA, or a second CCC

    with pytest.raises(ValueError, match=duplicated):
        valuation([holding(A, "10")], series, S[5])


# --- hypothetical scenarios must not touch saved holdings --------------------------------------


def test_valuation_does_not_modify_the_holdings_or_series_it_is_given():
    holdings = [holding(A, "10.5"), holding(B, "5")]
    series = [make_series(A, {5: 40.0}), make_series(B, {5: 120.0})]
    holdings_before, series_before = copy.deepcopy(holdings), copy.deepcopy(series)
    holding_objects = list(holdings)

    valuation(holdings, series, S[5])

    assert holdings == holdings_before  # same tickers, shares, ids and timestamps
    assert all(a is b for a, b in zip(holdings, holding_objects, strict=True))  # same order
    assert [h.shares for h in holdings] == [Decimal("10.5"), Decimal("5")]
    assert series == series_before


# --- invariants (PLAN section 9: weights sum to 1; values are shares x price) ------------------


def test_invariants_hold_for_many_seeded_random_portfolios():
    # 300 seeded portfolios of 1-8 holdings: shares with up to 6 decimals, prices to the cent.
    # Expected values come from exact rational arithmetic (Fraction), independent of the float code.
    rng = np.random.default_rng(33)
    for _ in range(300):
        n = int(rng.integers(1, 9))
        tickers = [f"{ascii_uppercase[i] * 3}.DEMO" for i in range(n)]
        shares = [Decimal(int(rng.integers(1, 5_000_000_000))).scaleb(-6) for _ in range(n)]
        prices = [round(float(rng.uniform(1.0, 1000.0)), 2) for _ in range(n)]
        holdings = [holding(t, s) for t, s in zip(tickers, shares, strict=True)]
        series = [make_series(t, {5: p}) for t, p in zip(tickers, prices, strict=True)]

        result = valuation(holdings, series, S[5])

        assert_matches_exact_arithmetic(result, tickers, shares, prices)


# Hypothesis: shares are 1e-6 to 5000 in steps of 1e-6 (the 6-decimal share limit); prices run
# from 1.00 to 1000.00 in cents. Up to 8 holdings, tickers AAA.DEMO, BBB.DEMO, ...
SHARES = st.integers(1, 5_000_000_000).map(lambda n: Decimal(n).scaleb(-6))
PRICES = st.integers(100, 100_000).map(lambda cents: cents / 100)
PORTFOLIOS = st.lists(st.tuples(SHARES, PRICES), min_size=1, max_size=8)
PROPERTY = settings(max_examples=100, deadline=None, derandomize=True)


def build(portfolio):
    """tickers, shares, prices, holdings and series for a drawn portfolio."""
    tickers = [f"{ascii_uppercase[i] * 3}.DEMO" for i in range(len(portfolio))]
    shares = [s for s, _ in portfolio]
    prices = [p for _, p in portfolio]
    holdings = [holding(t, s) for t, s in zip(tickers, shares, strict=True)]
    series = [make_series(t, {5: p}) for t, p in zip(tickers, prices, strict=True)]
    return tickers, shares, prices, holdings, series


@PROPERTY
@given(PORTFOLIOS)
def test_property_weights_sum_to_one_and_values_match_exact_arithmetic(portfolio):
    tickers, shares, prices, holdings, series = build(portfolio)

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], tickers)
    assert_matches_exact_arithmetic(result, tickers, shares, prices)


@PROPERTY
@given(PORTFOLIOS, st.integers(2, 10))
def test_property_scaling_every_share_count_scales_the_total_and_keeps_the_weights(portfolio, k):
    # Doubling (tripling, ...) every position is the same mix: weights unchanged, total x k.
    tickers, shares, prices, holdings, series = build(portfolio)
    scaled = [holding(t, s * k) for t, s in zip(tickers, shares, strict=True)]

    base = valuation(holdings, series, S[5])
    result = valuation(scaled, series, S[5])

    assert [p.weight for p in result.positions] == pytest.approx(
        [p.weight for p in base.positions], rel=1e-9, abs=1e-12
    )
    assert result.total_value == pytest.approx(k * base.total_value, rel=1e-9, abs=1e-12)


@PROPERTY
@given(PORTFOLIOS, st.data())
def test_property_holding_order_changes_only_the_order_of_the_positions(portfolio, data):
    tickers, shares, prices, holdings, series = build(portfolio)
    order = data.draw(st.permutations(range(len(holdings))))
    shuffled = [holdings[i] for i in order]

    base = valuation(holdings, series, S[5])
    result = valuation(shuffled, series, S[5])

    assert [p.ticker for p in result.positions] == [tickers[i] for i in order]
    assert result.total_value == pytest.approx(base.total_value, rel=1e-9, abs=1e-12)
    for ticker, position in by_ticker(result).items():
        assert position.weight == pytest.approx(by_ticker(base)[ticker].weight, rel=1e-9, abs=1e-12)
        assert position.value == pytest.approx(by_ticker(base)[ticker].value, rel=1e-9, abs=1e-12)


# --- extreme magnitudes: unrepresentable arithmetic is an error, never a wrong number ----------
#
# Proposed contract clarification (awaiting approval, the Task 3.3 numerical fix): a result is
# only returned when every position value, the total and every weight is a finite, positive
# float64. Each position value and weight must be positive on its own, even when the other holdings
# make the total valid. Otherwise `valuation()` raises `ValueError` ("... is not representable
# ..."), naming the ticker for a position value or weight and saying "total" for the total. It
# never leaks OverflowError or ZeroDivisionError, never clamps, never substitutes a price, and
# never silently drops or zeroes a holding. It never applies display rounding or quantization;
# ordinary float64 rounding is allowed, since many valid products and weights are not exact.
# No share or price limit is introduced: any valid `Holding` and `PriceSeries` that can be valued
# is.
#
# "Not representable" covers arithmetic failures only. A missing price still raises
# `DataUnavailable`, and the existing input-validation rules (empty holdings, duplicate tickers)
# are unchanged.
#
# Tolerances: values near 1e299 can only be compared relatively, so these use the plan's identity
# tolerance (rel=1e-9, abs=1e-12) rather than the abs=1e-6 used for dollar-sized hand examples.
# Prices are synthetic. CCC is used where the close is 5e-324 (the smallest positive float64):
# CCC's adj_close ratio of 0.9 keeps `adj_close` positive, while AAA's 0.5 would underflow it to 0.


def assert_all_finite_and_positive(result) -> None:
    """Every returned value, the total and every weight: finite and strictly positive."""
    numbers = [result.total_value]
    for p in result.positions:
        numbers += [p.price, p.value, p.weight]
    assert all(math.isfinite(x) and x > 0.0 for x in numbers)


def test_shares_beyond_float_range_are_valued_without_overflowing_the_conversion():
    # AAA: Decimal("1e309") shares x 1e-10 close = 1e299 exactly in real arithmetic.
    # float(Decimal("1e309")) is inf, so converting the shares first would give inf; the product
    # 1e309 x 1e-10 = 1e299 is representable, so the value must be finite. One holding: weight 1.
    # (The float 1e-10 is 1.0000000000000000364e-10, so the value is 1e299 to ~4e-17 relative.)
    result = valuation([holding(A, Decimal("1e309"))], [make_series(A, {5: 1e-10})], S[5])

    assert_result_shape(result, S[5], [A])
    assert_all_finite_and_positive(result)
    assert result.positions[0].shares == Decimal("1e309")
    assert result.positions[0].value == pytest.approx(1e299, rel=1e-9, abs=1e-12)
    assert result.total_value == pytest.approx(1e299, rel=1e-9, abs=1e-12)
    assert result.positions[0].weight == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_a_tiny_position_next_to_a_huge_one_is_kept_with_a_positive_weight():
    # AAA: Decimal("1e309") x 1e-10 = 1e299.   BBB: 1 share x 100.00 = 100.
    # total = 1e299 + 100 = 1e299 (100 is below float64 resolution at that size, as it must be).
    # weights: AAA 1e299 / 1e299 = 1;  BBB 100 / 1e299 = 1e-297 - tiny but representable (the
    # smallest normal float64 is 2.2e-308), so BBB must be returned, not dropped or zeroed.
    holdings = [holding(A, Decimal("1e309")), holding(B, "1")]
    series = [make_series(A, {5: 1e-10}), make_series(B, {5: 100.0})]

    result = valuation(holdings, series, S[5])

    assert_result_shape(result, S[5], [A, B])
    assert_all_finite_and_positive(result)
    assert [p.value for p in result.positions] == pytest.approx([1e299, 100.0], rel=1e-9, abs=1e-12)
    assert result.total_value == pytest.approx(1e299, rel=1e-9, abs=1e-12)
    assert result.positions[0].weight == pytest.approx(1.0, rel=1e-9, abs=1e-12)
    assert 0.0 < result.positions[1].weight < 1e-290  # 1e-297: positive, nowhere near zero or 1
    # 100 / 1.0000000000000000364e299 is 1e-297 to ~4e-17 relative; a ratio makes that checkable
    # (an absolute tolerance of 1e-12 would accept any weight, including 0).
    assert result.positions[1].weight / 1e-297 == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_a_total_beyond_float_range_is_a_value_error_not_an_overflow_error():
    # AAA and BBB: Decimal("1e308") shares x 1.00 close = 1e308 each. Each value is below the
    # largest float64 (1.797e308) but the total 2e308 is not representable. No result can state it.
    holdings = [holding(A, Decimal("1e308")), holding(B, Decimal("1e308"))]
    series = [make_series(A, {5: 1.0}), make_series(B, {5: 1.0})]

    with pytest.raises(ValueError, match="(?i)total.*not representable"):
        valuation(holdings, series, S[5])


def test_a_product_beyond_float_range_is_a_value_error_naming_the_ticker():
    # AAA: Decimal("1e308") x 10.00 = 1e309, above the largest float64. BBB is an ordinary
    # 5 x 120.00 = 600 position and must not mask the failure.
    holdings = [holding(A, Decimal("1e308")), holding(B, "5")]
    series = [make_series(A, {5: 10.0}), make_series(B, {5: 120.0})]

    with pytest.raises(ValueError, match=f"(?i){A}.*not representable"):
        valuation(holdings, series, S[5])


def test_a_product_that_underflows_to_zero_is_a_value_error_not_zero_or_division_by_zero():
    # CCC: 0.000001 shares x 5e-324 close = 5e-330 in real arithmetic. The smallest positive
    # float64 is 5e-324, so the value would round to 0.0 and the total would be 0 (ZeroDivisionError
    # on the weight). A zero value is not a valuation, so this is an error naming CCC.
    with pytest.raises(ValueError, match=f"(?i){C}.*not representable"):
        valuation([holding(C, "0.000001")], [make_series(C, {5: 5e-324})], S[5])


def test_an_underflowing_position_cannot_be_hidden_by_a_valid_one():
    # AAA is ordinary: 10 x 40.00 = 400. CCC underflows as above. Returning AAA alone (weight 1) or
    # CCC with value 0.0 (weight 0) would silently drop or zero a holding, so this is an error.
    holdings = [holding(A, "10"), holding(C, "0.000001")]
    series = [make_series(A, {5: 40.0}), make_series(C, {5: 5e-324})]

    with pytest.raises(ValueError, match=f"(?i){C}.*not representable"):
        valuation(holdings, series, S[5])


def test_a_weight_that_underflows_to_zero_is_a_value_error_naming_the_ticker():
    # AAA: Decimal("1e308") x 1.00 = 1e308.   BBB: 1 share x 1e-20 close = 1e-20 (representable).
    # BBB's weight is 1e-20 / 1e308 = 1e-328, below the smallest positive float64 (5e-324), so it
    # would be reported as 0.0 - an effectively dropped holding. That is an error, not a result.
    holdings = [holding(A, Decimal("1e308")), holding(B, "1")]
    series = [make_series(A, {5: 1.0}), make_series(B, {5: 1e-20})]

    with pytest.raises(ValueError, match=f"(?i){B}.*not representable"):
        valuation(holdings, series, S[5])


# --- rounding boundaries: float64 rounding happens once, on the exact result ---------------------
#
# Proposed contract clarification (awaiting approval, the second Task 3.3 numerical fix): whether a
# product, the total or a weight is representable, and which float64 it becomes, is decided by
# correctly rounding the EXACT result once (round half to even, as IEEE 754 does for a single
# operation). No intermediate rounding may move a value across the overflow edge, the underflow
# edge, or to a neighbouring float64. Everything else in the earlier contract is unchanged.
#
# Helper: a flat series whose adj_close equals the raw close. The usual `make_series` ratios would
# turn an adjusted close of 5e-324 (the smallest positive float64, exactly 2**-1074) into 0.0.

SMALLEST = 5e-324  # exactly 2**-1074, the unit used below
LARGEST = 1.7976931348623157e308  # (2**54 - 2) * 2**970, the largest float64
HALFWAY_TO_OVERFLOW = (2**54 - 1) * 2**970  # exactly midway between LARGEST and 2**1024


def make_flat_series(ticker: str, close: float) -> PriceSeries:
    """One bar on S[5] with adj_close equal to the raw close."""
    frame = pd.DataFrame(
        {"close": [close], "adj_close": [close]}, index=pd.DatetimeIndex([pd.Timestamp(S[5])])
    )
    return PriceSeries(ticker, "synthetic-test", frame)


def test_an_exact_value_just_below_the_overflow_midpoint_rounds_down_to_the_largest_float():
    # Shares = (2**54 - 1) x 2**970 - 1, a 309-digit integer; close 1.0 (raw and adjusted).
    # The largest float64 is (2**54 - 2) x 2**970, and the next step up would be 2**1024 =
    # 2**54 x 2**970. The midpoint between them is H = (2**54 - 1) x 2**970. The exact product
    # H - 1 is one below that midpoint, so it correctly rounds DOWN to 1.7976931348623157e308,
    # which is representable. (Rounding the product to 50 digits first gives
    # 1.79769313486231580793...e308, past the midpoint, which wrongly overflows.)
    # One holding: value = total = 1.7976931348623157e308, weight = 1.
    shares = Decimal(HALFWAY_TO_OVERFLOW - 1)

    result = valuation([holding(A, shares)], [make_flat_series(A, 1.0)], S[5])

    assert_result_shape(result, S[5], [A])
    assert_all_finite_and_positive(result)
    assert result.positions[0].shares == shares
    assert result.positions[0].value == pytest.approx(LARGEST, rel=1e-9, abs=1e-12)
    assert result.total_value == pytest.approx(LARGEST, rel=1e-9, abs=1e-12)
    assert result.positions[0].weight == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_an_exact_value_at_the_overflow_midpoint_is_not_representable():
    # Extra boundary check (not in your list - drop it if you disagree). Shares = H exactly, the
    # midpoint. A tie rounds to the neighbour with the even last bit; LARGEST's last bit is 1 (odd)
    # and 2**1024 is even, so the tie goes UP and overflows. This is the other side of the edge,
    # so the fix cannot "pass" the case above by never overflowing.
    shares = Decimal(HALFWAY_TO_OVERFLOW)

    with pytest.raises(ValueError, match=f"(?i){A}.*not representable"):
        valuation([holding(A, shares)], [make_flat_series(A, 1.0)], S[5])


def test_a_subnormal_product_is_correctly_rounded_not_truncated_by_intermediate_rounding():
    # 3.5 shares x 5e-324 close (raw and adjusted). 5e-324 is exactly 2**-1074, one "unit".
    # Exact product = 3.5 units, a tie between 3 and 4 units (3 x 5e-324 = 1.5e-323 and
    # 4 x 5e-324 = 2e-323). Round half to even picks 4 units = 2e-323. (Rounding the product to
    # 50 digits first lands just below 3.5 units and returns 3 units = 1.5e-323.)
    # Compared in units so the absolute tolerance (1e-12) cannot hide the one-unit error:
    # value / 5e-324 = 4, total / 5e-324 = 4, weight = 1.
    result = valuation([holding(A, "3.5")], [make_flat_series(A, SMALLEST)], S[5])

    assert_result_shape(result, S[5], [A])
    assert_all_finite_and_positive(result)
    assert result.positions[0].value / SMALLEST == pytest.approx(4.0, rel=1e-9, abs=1e-12)
    assert result.total_value / SMALLEST == pytest.approx(4.0, rel=1e-9, abs=1e-12)
    assert result.positions[0].weight == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_half_a_unit_below_the_smallest_float_rounds_to_zero_and_is_not_representable():
    # Extra boundary check (not in your list - drop it if you disagree). 0.5 shares x 5e-324 is
    # exactly half a unit: a tie between 0 and 1 unit. Half to even picks 0, a value of zero is
    # not a valuation, so this is an error naming the ticker, not a result of 0 or 5e-324.
    with pytest.raises(ValueError, match=f"(?i){A}.*not representable"):
        valuation([holding(A, "0.5")], [make_flat_series(A, SMALLEST)], S[5])


# --- absurd exponents: bounded, never a hang or a memory blow-up -------------------------------
#
# A `Holding` accepts any finite positive Decimal with at most 6 decimal places, including
# Decimal("1e999999999999999999"). Building an exact Fraction from that would need a number with
# 10**18 digits, so an implementation must reject (or reduce) such inputs by range BEFORE any
# exact arithmetic. These cases run in a SEPARATE PROCESS with a hard timeout, so a regression
# fails the test in bounded time instead of hanging the suite. They need no network.
#
# Each case is a list of (ticker, shares, raw = adjusted close). Expected, from exact arithmetic:
#   * an exact product at or above 2**1024 (about 1.797e308) is not representable: ValueError,
#     naming the ticker; and an unrepresentable position is never hidden by a valid one;
#   * a representable product is returned, rounded once: 1e600 x 5e-324 = 4.940656458412465e276
#     and 1e400 x 1e-100 = 1e300 (the float 1e-100 is 1.00000000000000002e-100), weight 1.

ABSURD_TIMEOUT_SECONDS = 120  # typical run is a few seconds, almost all of it importing pandas

_ABSURD_SCRIPT = """
import json, sys
from datetime import date
from decimal import Decimal
import pandas as pd
from copilot.domain import Holding
from copilot.engine.valuation import valuation
from copilot.market_data.provider import PriceSeries

SESSION = date(2024, 1, 3)  # a Wednesday and an XNYS session

def series(ticker, close):
    frame = pd.DataFrame(
        {"close": [close], "adj_close": [close]}, index=pd.DatetimeIndex([pd.Timestamp(SESSION)])
    )
    return PriceSeries(ticker, "synthetic-test", frame)

outcomes = {}
for case in json.loads(sys.argv[1]):
    holdings = [Holding(ticker=t, shares=Decimal(s)) for t, s, _ in case["positions"]]
    prices = [series(t, c) for t, _, c in case["positions"]]
    try:
        r = valuation(holdings, prices, SESSION)
        outcomes[case["id"]] = {
            "kind": "result",
            "values": [p.value for p in r.positions],
            "weights": [p.weight for p in r.positions],
            "total": r.total_value,
        }
    except BaseException as error:
        outcomes[case["id"]] = {"kind": type(error).__name__, "message": str(error)}
print(json.dumps(outcomes))
"""

ABSURD_CASES = [
    {"id": "exponent-1e18", "positions": [(A, "1e999999999999999999", 1.0)]},
    {"id": "exponent-9e18-with-large-price", "positions": [(A, "9e999999999999999999", 1e300)]},
    {"id": "exponent-1e999999", "positions": [(A, "1e999999", 1.0)]},
    {"id": "product-1e700-times-smallest", "positions": [(A, "1e700", 5e-324)]},
    {
        "id": "absurd-cannot-be-hidden-by-a-valid-position",
        "positions": [(A, "10", 40.0), (B, "1e999999999999999999", 1.0)],
    },
    {"id": "representable-1e600-times-smallest", "positions": [(A, "1e600", 5e-324)]},
    {"id": "representable-1e400-times-small", "positions": [(A, "1e400", 1e-100)]},
]


@pytest.fixture(scope="module")
def absurd_outcomes():
    """Run every absurd case once in a child process; fail in bounded time if it does not finish."""
    try:
        done = subprocess.run(
            [sys.executable, "-c", _ABSURD_SCRIPT, json.dumps(ABSURD_CASES)],
            capture_output=True,
            text=True,
            timeout=ABSURD_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"valuation did not finish within {ABSURD_TIMEOUT_SECONDS}s: it is not bounded")
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    ("case_id", "named_ticker"),
    [
        ("exponent-1e18", A),
        ("exponent-9e18-with-large-price", A),
        ("exponent-1e999999", A),
        ("product-1e700-times-smallest", A),
        ("absurd-cannot-be-hidden-by-a-valid-position", B),
    ],
)
def test_absurd_products_are_value_errors_naming_the_ticker_in_bounded_time(
    absurd_outcomes, case_id, named_ticker
):
    # Not OverflowError, MemoryError or a hang: a ValueError that says what is wrong and where.
    outcome = absurd_outcomes[case_id]

    assert outcome["kind"] == "ValueError", outcome
    assert "not representable" in outcome["message"]
    assert named_ticker in outcome["message"]


@pytest.mark.parametrize(
    ("case_id", "expected_value"),
    [
        ("representable-1e600-times-smallest", 4.940656458412465e276),
        ("representable-1e400-times-small", 1e300),
    ],
)
def test_huge_share_counts_with_a_representable_product_are_still_valued(
    absurd_outcomes, case_id, expected_value
):
    # The range check must reject only what truly cannot be represented. 1e600 shares x 5e-324 and
    # 1e400 shares x 1e-100 are both far inside float64 once multiplied, so they must be returned.
    outcome = absurd_outcomes[case_id]

    assert outcome["kind"] == "result", outcome
    assert outcome["values"] == pytest.approx([expected_value], rel=1e-9, abs=1e-12)
    assert outcome["total"] == pytest.approx(expected_value, rel=1e-9, abs=1e-12)
    assert outcome["weights"] == pytest.approx([1.0], rel=1e-9, abs=1e-12)
