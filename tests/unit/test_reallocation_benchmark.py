"""Task 3.9 (stage 1, revision 2): the keyword-only `benchmark=None` extension of `simulate()`
(Q5 in tests/unit/test_context.py; PLAN section 6, "Identical dates" and data rules 3-5).

Kept in its own file so the approved Task 3.8 file, tests/unit/test_reallocation.py, is not edited.

Contract (approved by the user in revision 3)
---------------------------------------------
    simulate(holdings, trades, series, start, end, session, *, benchmark=None) -> Reallocation

* benchmark=None, or omitted: exactly the approved Task 3.8 behaviour.
* benchmark=<ticker>: the benchmark joins the ONE align() call and the ONE performance_window()
  call (held tickers in holding order, then buy tickers in trade order, then the benchmark if not
  already listed). Before and after therefore still share one alignment and one performance
  window, and a benchmark gap or late start shortens both. The benchmark is never a position: no
  price lookup, weight, risk contribution or concentration entry, and no new warning code.
* A benchmark with no series raises DataUnavailable naming it.
* Keyword-only: passing it positionally raises TypeError.

How the numbers are built
-------------------------
* `T` is every XNYS session from 2023-01-03 to 2024-05-23 (index k). Bars on every session from
  `first` (default 2023-01-03) except `missing`. RAW close constant (A 250, B 400, C 560, X 500);
  ADJUSTED close 100 at k = 0, then x(1 + amp) on odd k and x(1 - amp) on even k (A 1%, B 0.5%,
  C 2%, X 1%), computed through missing bars. Every ticker moves in step.
* Window 2023-05-23 .. 2024-05-23, session 2024-05-23: 253 sessions, 252 returns (126 "+", 126 "-").
* Holdings A 20 (5000), B 5 (2000). Trade: sell half of A (10 x 250 = 2500) for C:
  2500 / 560 = 125/28 C. After values 2500, 2000, 2500 -> weights 5/14, 2/7, 5/14.
* X missing 2024-01-02: the returns dated 2024-01-02 (k = 250, "-") and 2024-01-03 (k = 251, "+")
  are dropped -> 250 returns, still 125 "+" and 125 "-" (mean 0); the latest continuous run is
  2024-01-03 .. 2024-05-23 = 99 sessions.
    before: a = (5/7)(0.01) + (2/7)(0.005) = 0.06/7 = 0.008571429
    after:  a = (5/14)(0.01) + (4/14)(0.005) + (5/14)(0.02) = 0.17/14 = 0.012142857
    vol = a sqrt(252 x 250 / 249) = a x 15.906352 -> before 0.136340, after 0.193149
* X first bar 2023-07-03 (2023-07-04 is a holiday): base 2023-07-03; 226 sessions to 2024-05-23,
  225 returns from 2023-07-05.
* Hand examples abs=1e-6; identities rel=1e-9 / abs=1e-12. Dates, counts and Fractions exact.
"""

from datetime import date
from fractions import Fraction

import pandas as pd
import pytest

import copilot.engine.reallocation as reallocation_module
from copilot.domain import Holding, Trade
from copilot.engine.alignment import (
    DROPPED_OBSERVATIONS,
    PERFORMANCE_SUBWINDOW,
    WINDOW_SHORTENED,
    DataUnavailable,
    PerformanceWindow,
    RiskWindow,
    align,
)
from copilot.engine.reallocation import simulate
from copilot.engine.risk import risk
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

T = consecutive_sessions(date(2023, 1, 3), date(2024, 5, 23))
A, B, C, X = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO", "IDX.DEMO"
CLOSE = {A: 250.0, B: 400.0, C: 560.0, X: 500.0}
AMP = {A: 0.01, B: 0.005, C: 0.02, X: 0.01}
START, END, SESSION = date(2023, 5, 23), date(2024, 5, 23), date(2024, 5, 23)
GAP = date(2024, 1, 2)
HAND = {"abs": 1e-6}
IDENTITY = {"rel": 1e-9, "abs": 1e-12}


def make_series(
    ticker: str, first: date = date(2023, 1, 3), missing: tuple[date, ...] = ()
) -> PriceSeries:
    adj, dates, closes, adjs = 100.0, [], [], []
    for k, day in enumerate(T):
        if k > 0:
            adj *= 1 + AMP[ticker] if k % 2 == 1 else 1 - AMP[ticker]
        if day < first or day in missing:
            continue
        dates.append(day)
        closes.append(CLOSE[ticker])
        adjs.append(adj)
    frame = pd.DataFrame({"close": closes, "adj_close": adjs}, index=pd.DatetimeIndex(dates))
    return PriceSeries(ticker, "synthetic-test", frame)


def holdings() -> list[Holding]:
    return [Holding(ticker=A, shares="20"), Holding(ticker=B, shares="5")]


def trades() -> list[Trade]:
    return [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")]


def series_with(x: PriceSeries | None) -> list[PriceSeries]:
    out = [make_series(A), make_series(B), make_series(C)]
    return out if x is None else out + [x]


def run(series, **kwargs):
    return simulate(holdings(), trades(), series, START, END, SESSION, **kwargs)


def codes(result) -> list[str]:
    return [w.code for w in result.warnings]


def assert_same(result, expected) -> None:
    """Everything a benchmark could wrongly change: exact fields exactly, floats to IDENTITY."""

    def exact(r):
        return (
            r.risk_window,
            r.performance_window,
            r.warnings,
            r.assumptions,
            [(p.ticker, p.shares) for p in r.before.positions],
            [(p.ticker, p.shares) for p in r.after.positions],
        )

    def floats(r):
        return [p.weight for p in r.before.positions + r.after.positions] + [
            r.before.risk.volatility,
            r.after.risk.volatility,
            r.before.performance.total_return,
            r.after.performance.total_return,
        ]

    assert exact(result) == exact(expected)
    assert floats(result) == pytest.approx(floats(expected), **IDENTITY)


def test_b1_omitted_benchmark_keeps_the_approved_behaviour():
    # A gappy X series is passed but no benchmark is named: X is ignored, as approved in 3.8.
    result = run(series_with(make_series(X, missing=(GAP,))))
    assert result.risk_window == RiskWindow(date(2023, 5, 24), END, 252)
    assert result.performance_window == PerformanceWindow(START, END, 253)
    assert result.warnings == ()


def test_b2_explicit_none_equals_omitted():
    series = series_with(make_series(X, missing=(GAP,)))
    assert_same(run(series, benchmark=None), run(series))


def test_b3_benchmark_gap_shortens_both_sides():
    result = run(series_with(make_series(X, missing=(GAP,))), benchmark=X)
    assert result.risk_window == RiskWindow(date(2023, 5, 24), END, 250)
    assert result.performance_window == PerformanceWindow(date(2024, 1, 3), END, 99)
    assert codes(result) == [DROPPED_OBSERVATIONS, PERFORMANCE_SUBWINDOW]
    assert all(X in w.message for w in result.warnings)
    # Both growth paths run over the same 99 sessions (V_0 .. V_98).
    assert len(result.before.performance.growth) == 99
    assert len(result.after.performance.growth) == 99
    # Hand values on the shortened risk window (n = 250, mean 0).
    assert result.before.risk.volatility == pytest.approx(0.136340, **HAND)
    assert result.after.risk.volatility == pytest.approx(0.193149, **HAND)


def test_b3_volatilities_match_the_approved_functions_on_the_shared_alignment():
    series = series_with(make_series(X, missing=(GAP,)))
    result = run(series, benchmark=X)
    returns = align(series, START, END).returns
    for scenario in (result.before, result.after):
        weights = {p.ticker: p.weight for p in scenario.positions}
        expected = risk(weights, returns[list(weights)]).volatility
        assert scenario.risk.volatility == pytest.approx(expected, **IDENTITY)


def test_b4_the_benchmark_is_never_a_position():
    result = run(series_with(make_series(X, missing=(GAP,))), benchmark=X)
    assert [p.ticker for p in result.before.positions] == [A, B]
    assert [p.ticker for p in result.after.positions] == [A, B, C]
    assert set(result.before.risk.risk_contributions) == {A, B}
    assert set(result.after.risk.risk_contributions) == {A, B, C}
    # Trade accounting is unchanged: 125/28 C bought; weights 5/14, 2/7, 5/14.
    assert result.trades[0].shares_bought == Fraction(125, 28)
    assert [p.weight for p in result.after.positions] == pytest.approx(
        [5 / 14, 2 / 7, 5 / 14], **HAND
    )
    assert result.before.concentration.hhi == pytest.approx(29 / 49, **HAND)


def test_b5_late_benchmark_history_shortens_both_sides():
    result = run(series_with(make_series(X, first=date(2023, 7, 3))), benchmark=X)
    assert result.risk_window == RiskWindow(date(2023, 7, 5), END, 225)
    assert result.performance_window == PerformanceWindow(date(2023, 7, 3), END, 226)
    assert codes(result) == [WINDOW_SHORTENED, WINDOW_SHORTENED]
    assert all(X in w.message and "2023-07-03" in w.message for w in result.warnings)


@pytest.mark.parametrize("benchmark", [A, C], ids=["held", "bought"])
def test_b6_a_benchmark_already_involved_changes_nothing(benchmark):
    series = series_with(None)
    assert_same(run(series, benchmark=benchmark), run(series))


def test_b7_one_shared_alignment_and_one_performance_window(monkeypatch):
    calls = {"align": [], "performance_window": []}
    for name in calls:
        original = getattr(reallocation_module, name)

        def spy(series, start, end, _name=name, _original=original):
            calls[_name].append([s.ticker for s in series])
            return _original(series, start, end)

        monkeypatch.setattr(reallocation_module, name, spy)
    run(series_with(make_series(X)), benchmark=X)
    assert calls == {"align": [[A, B, C, X]], "performance_window": [[A, B, C, X]]}


@pytest.mark.parametrize("benchmark", [A, C], ids=["held", "bought"])
def test_b7_an_involved_benchmark_is_not_listed_twice(monkeypatch, benchmark):
    seen = []
    original = reallocation_module.align

    def spy(series, start, end):
        seen.append([s.ticker for s in series])
        return original(series, start, end)

    monkeypatch.setattr(reallocation_module, "align", spy)
    run(series_with(None), benchmark=benchmark)
    assert seen == [[A, B, C]]


def test_b8_benchmark_without_a_series_is_unavailable():
    with pytest.raises(DataUnavailable, match=X):
        run(series_with(None), benchmark=X)


def test_b9_benchmark_is_keyword_only():
    with pytest.raises(TypeError):
        simulate(holdings(), trades(), series_with(make_series(X)), START, END, SESSION, X)
