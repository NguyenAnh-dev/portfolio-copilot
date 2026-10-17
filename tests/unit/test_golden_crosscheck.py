"""Task 3.10: golden cross-check of the engine against values worked out outside it.

The inputs are `tests/fixtures/golden/golden_prices.csv` (fully synthetic) and the expected values
are `golden_expected.json`, derived from the prices by closed-form arithmetic and by an independent
script that reads only the prices (recipe in the fixture README). The engine is never used to make
an expected value. Spreadsheet comparisons use `pytest.approx(rel=1e-8)` (PLAN section 6, rule 8);
identity checks (sums, unit diagonals, fixture integrity) use rel=1e-9, abs=1e-12; dates, counts
and codes are exact.
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from copilot.domain import Holding
from copilot.engine.alignment import WINDOW_SHORTENED
from copilot.engine.analysis import run_analysis, run_comparison
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import VersionedSeries

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "golden"
EXPECTED = json.loads((FIXTURES / "golden_expected.json").read_text(encoding="utf-8"))
CSV = FIXTURES / "golden_prices.csv"

SOURCE = "synthetic-golden"
FETCHED = datetime(2024, 3, 28, 20, 30, tzinfo=UTC)
NOW = datetime(2024, 3, 28, 21, 0, tzinfo=UTC)
TICKERS = EXPECTED["tickers"]
A, B, X = TICKERS["a"], TICKERS["b"], TICKERS["x"]
REL = 1e-8
IDENTITY_REL = 1e-9
IDENTITY_ABS = 1e-12
CYCLE = {
    "a": [0.02, -0.02, 0.01, -0.01],
    "b": [0.03, -0.01, -0.03, 0.01],
    "x": [0.01, -0.01, -0.01, 0.01],
}


def approx(value):
    return pytest.approx(value, rel=REL)


def identity(value):
    return pytest.approx(value, rel=IDENTITY_REL, abs=IDENTITY_ABS)


def load_frames() -> dict[str, pd.DataFrame]:
    raw = pd.read_csv(CSV, index_col="date", parse_dates=True)
    return {
        key: raw[[f"{key}_close", f"{key}_adj_close"]].set_axis(["close", "adj_close"], axis=1)
        for key in TICKERS
    }


def market() -> dict[str, VersionedSeries]:
    return {
        TICKERS[key]: VersionedSeries(
            PriceSeries(TICKERS[key], SOURCE, frame), f"golden-{key}", FETCHED
        )
        for key, frame in load_frames().items()
    }


def holdings() -> list[Holding]:
    return [
        Holding(ticker=A, shares=EXPECTED["shares"]["a"]),
        Holding(ticker=B, shares=EXPECTED["shares"]["b"]),
    ]


@pytest.fixture(scope="module")
def analysis():
    return run_analysis(holdings(), market(), benchmark=X, lookback_years=1, now=NOW)


@pytest.fixture(scope="module")
def comparison():
    return run_comparison(holdings(), market(), benchmark=X, lookback_years=1, now=NOW)


def test_g1_fixture_integrity():
    frames = load_frames()
    sessions = consecutive_sessions(date(2024, 1, 2), date(2024, 3, 28))
    assert len(sessions) == 61
    assert (sessions[-1] - sessions[0]).days == EXPECTED["calendar_days"]
    for key, frame in frames.items():
        assert [ts.date() for ts in frame.index] == list(sessions)
        expected_close = {"a": 50.0, "b": 25.0, "x": 100.0}[key]
        for close in frame["close"]:
            assert close == identity(expected_close)
        assert (frame["adj_close"] > 0).all()
        assert TICKERS[key].endswith(".DEMO")
        returns = frame["adj_close"].pct_change().dropna().to_numpy()
        for t, r in enumerate(returns):
            assert r == identity(CYCLE[key][t % 4])


def test_g2_valuation(analysis):
    v = analysis.result.valuation
    exp = EXPECTED["valuation"]
    assert v.session == date(2024, 3, 28)
    assert v.total_value == approx(exp["total"])
    for position, key in zip(v.positions, ("a", "b"), strict=True):
        assert position.ticker == TICKERS[key]
        assert position.price == approx(exp["price"][key])
        assert position.value == approx(exp["value"][key])
        assert position.weight == approx(exp["weight"][key])


def test_g3_context_and_windows(analysis):
    ctx = analysis.context
    win = EXPECTED["windows"]
    assert ctx.valuation_session == date.fromisoformat(EXPECTED["valuation_session"])
    assert ctx.benchmark == X
    assert ctx.risk_window.start == date.fromisoformat(win["risk"]["start"])
    assert ctx.risk_window.end == date.fromisoformat(win["risk"]["end"])
    assert ctx.risk_window.observations == win["risk"]["observations"]
    assert ctx.performance_window.start == date.fromisoformat(win["performance"]["start"])
    assert ctx.performance_window.end == date.fromisoformat(win["performance"]["end"])
    assert ctx.performance_window.sessions == win["performance"]["sessions"]
    coverage = {c.ticker: c for c in analysis.result.coverage}
    assert set(coverage) == {A, B, X}
    for c in coverage.values():
        assert (c.candidate_returns, c.valid_returns, c.missing_returns) == (60, 60, 0)


def test_g4_only_window_shortened_warnings(analysis):
    assert [w.code for w in analysis.warnings] == [WINDOW_SHORTENED, WINDOW_SHORTENED]


def test_g5_covariance(analysis):
    cov = analysis.result.risk.covariance
    exp = EXPECTED["covariance"]
    assert cov.loc[A, A] == approx(exp["aa"])
    assert cov.loc[B, B] == approx(exp["bb"])
    assert cov.loc[A, B] == approx(exp["ab"])
    assert cov.loc[B, A] == approx(exp["ab"])


def test_g6_portfolio_volatility(analysis):
    assert analysis.result.risk.volatility == approx(EXPECTED["portfolio"]["volatility"])


def test_g7_risk_contributions(analysis):
    rc = analysis.result.risk.risk_contributions
    exp = EXPECTED["portfolio"]["risk_contribution"]
    assert rc[A] == approx(exp["a"])
    assert rc[B] == approx(exp["b"])
    assert sum(rc.values()) == identity(1.0)


def test_g8_correlations(analysis):
    corr = analysis.result.risk.correlations
    expected = EXPECTED["portfolio"]["correlation_ab"]
    assert corr[A][B] == approx(expected)
    assert corr[B][A] == approx(expected)
    assert corr[A][A] == identity(1.0)
    assert corr[B][B] == identity(1.0)


def test_g9_growth_path(analysis):
    growth = analysis.result.performance.growth
    exp = EXPECTED["portfolio"]["growth"]
    assert len(growth) == 61
    for name, position in (
        ("v0", 0),
        ("v1", 1),
        ("v2", 2),
        ("v3", 3),
        ("v4", 4),
        ("v59", 59),
        ("v60", 60),
    ):
        assert growth.iloc[position] == approx(exp[name])


def test_g10_total_and_annualized_return(analysis):
    perf = analysis.result.performance
    exp = EXPECTED["portfolio"]
    assert perf.total_return == approx(exp["total_return"])
    assert perf.annualized_return == approx(exp["annualized_return"])


def test_g11_max_drawdown(analysis):
    assert analysis.result.performance.max_drawdown == approx(EXPECTED["portfolio"]["max_drawdown"])


def test_g12_concentration(analysis):
    c = analysis.result.concentration
    exp = EXPECTED["concentration"]
    assert c.largest_weight == approx(exp["largest_weight"])
    assert c.top3_weight == approx(exp["top3_weight"])
    assert c.hhi == approx(exp["hhi"])
    assert c.effective_positions == approx(exp["effective_positions"])


def test_g13_benchmark_beta_correlation_volatility(comparison):
    result = comparison.result
    exp = EXPECTED["benchmark"]
    assert result.benchmark == X
    assert result.benchmark_volatility == approx(exp["volatility"])
    assert result.beta == approx(exp["beta"])
    assert result.correlation == approx(exp["correlation"])


def test_g14_benchmark_performance_and_portfolio_agreement(comparison):
    result = comparison.result
    exp = EXPECTED["benchmark"]
    port = EXPECTED["portfolio"]
    bench = result.benchmark_performance
    assert bench.total_return == approx(exp["total_return"])
    assert bench.annualized_return == approx(exp["annualized_return"])
    assert bench.max_drawdown == approx(exp["max_drawdown"])
    assert result.portfolio_volatility == approx(port["volatility"])
    assert result.portfolio_performance.total_return == approx(port["total_return"])
    assert result.portfolio_performance.annualized_return == approx(port["annualized_return"])
    assert result.portfolio_performance.max_drawdown == approx(port["max_drawdown"])


def test_g15_analysis_and_comparison_share_context(analysis, comparison):
    assert analysis.context.context_id == comparison.context.context_id
    assert analysis.context.risk_window == comparison.context.risk_window
    assert analysis.context.performance_window == comparison.context.performance_window
    assert analysis.context.valuation_session == comparison.context.valuation_session
    assert analysis.base_portfolio_hash == comparison.base_portfolio_hash


def test_g16_inputs_are_not_modified():
    held, series = holdings(), market()
    held_before = [h.model_copy() for h in held]
    frames_before = {t: v.series.to_frame().copy() for t, v in series.items()}
    run_analysis(held, series, benchmark=X, lookback_years=1, now=NOW)
    run_comparison(held, series, benchmark=X, lookback_years=1, now=NOW)
    assert held == held_before
    for ticker, frame in frames_before.items():
        pd.testing.assert_frame_equal(series[ticker].series.to_frame(), frame)
