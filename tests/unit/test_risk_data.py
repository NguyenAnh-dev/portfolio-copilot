import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.engine.analysis import run_analysis, run_comparison
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider
from overview_data import DEMO_BENCHMARK
from risk_data import (
    ASSUMPTIONS_NOTE,
    CONCENTRATION_NOTE,
    DEFAULT_LOOKBACK,
    LOOKBACKS,
    all_warnings,
    concentration_rows,
    data_dates,
    drawdown_percent_series,
    growth_percent_frame,
    hypothetical_label,
    load_risk,
    metric_rows,
    number,
    pct,
    provenance_line,
    risk_contribution_frame,
    window_lines,
)
from sample_portfolios import DEMO_SAMPLE, replace_with_sample

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)
LATEST = latest_completed_session(NOW)

# The app runs on the frozen test clock (clock_support.FROZEN_NOW), never the real date.
pytestmark = pytest.mark.usefixtures("frozen_now")


def _engine():
    return create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )


def _service(provider):
    return MarketDataService(provider, PriceCache(_engine()), clock=lambda: NOW)


def _demo_holdings():
    return [Holding(ticker=t, shares=s) for t, s in DEMO_SAMPLE.positions]


class WobbleProvider:
    """Fully synthetic closes that change every session; `skip[ticker]` removes one session."""

    def __init__(self, skip=None):
        self.skip = skip or {}

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        phase = sum(map(ord, ticker))
        closes = [50 + 5 * np.sin(i / 7 + phase) + i * 0.01 for i in range(len(sessions))]
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        if ticker in self.skip:
            frame = frame.drop(pd.Timestamp(self.skip[ticker]))
        return PriceSeries(ticker=ticker, source="fake", data=frame)


# --- the displayed numbers are the engine's numbers ---------------------------------------------


@pytest.mark.parametrize("label", list(LOOKBACKS))
def test_view_matches_direct_engine_calls_for_every_lookback(label):
    holdings = _demo_holdings()
    service = _service(SyntheticProvider())
    fetched = []
    real_get_series = service.get_series
    service.get_series = lambda *args: fetched.append(real_get_series(*args)) or fetched[-1]
    view = load_risk(holdings, "demo", service, LOOKBACKS[label], NOW)

    series = fetched[0]
    analysis = run_analysis(
        holdings, series, benchmark=DEMO_BENCHMARK, lookback_years=LOOKBACKS[label], now=NOW
    )
    comparison = run_comparison(
        holdings, series, benchmark=DEMO_BENCHMARK, lookback_years=LOOKBACKS[label], now=NOW
    )

    assert view.analysis.context.context_id == analysis.context.context_id
    assert view.analysis.context == view.comparison.context
    assert view.analysis.result.risk.volatility == pytest.approx(
        analysis.result.risk.volatility, rel=1e-9, abs=1e-12
    )
    assert view.analysis.result.risk.risk_contributions == pytest.approx(
        analysis.result.risk.risk_contributions, rel=1e-9, abs=1e-12
    )
    for field in ("largest_weight", "top3_weight", "hhi", "effective_positions"):
        assert getattr(view.analysis.result.concentration, field) == pytest.approx(
            getattr(analysis.result.concentration, field), rel=1e-9, abs=1e-12
        )
    assert view.comparison.result.beta == pytest.approx(comparison.result.beta, rel=1e-9, abs=1e-12)

    rows = {r.label: r for r in metric_rows(view)}
    portfolio = comparison.result.portfolio_performance
    benchmark = comparison.result.benchmark_performance
    assert rows["Annualized volatility"].portfolio == pct(comparison.result.portfolio_volatility)
    assert rows["Annualized volatility"].benchmark == pct(comparison.result.benchmark_volatility)
    assert rows["Total return"].portfolio == pct(portfolio.total_return)
    assert rows["Total return"].benchmark == pct(benchmark.total_return)
    assert rows["Annualized return"].portfolio == pct(portfolio.annualized_return)
    assert rows["Max drawdown"].portfolio == pct(portfolio.max_drawdown)
    assert rows["Max drawdown"].benchmark == pct(benchmark.max_drawdown)
    assert rows["Beta vs benchmark"].portfolio == f"{comparison.result.beta:.2f}"
    assert rows["Correlation"].portfolio == f"{comparison.result.correlation:.2f}"

    concentration = analysis.result.concentration
    assert dict(concentration_rows(view)) == {
        "Largest position": pct(concentration.largest_weight),
        "Top-3 positions": pct(concentration.top3_weight),
        "HHI (position concentration)": f"{concentration.hhi:.4f}",
        "Effective number of positions": f"{concentration.effective_positions:.2f}",
    }


def test_analysis_and_comparison_agree_on_the_portfolio_metrics():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    from_analysis = view.analysis.result.performance
    from_comparison = view.comparison.result.portfolio_performance
    assert from_analysis.total_return == pytest.approx(
        from_comparison.total_return, rel=1e-9, abs=1e-12
    )
    assert from_analysis.max_drawdown == pytest.approx(
        from_comparison.max_drawdown, rel=1e-9, abs=1e-12
    )
    assert view.analysis.result.risk.volatility == pytest.approx(
        view.comparison.result.portfolio_volatility, rel=1e-9, abs=1e-12
    )


def test_chart_series_start_at_zero_percent_on_the_same_dates_and_end_at_the_total_return():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    frame = growth_percent_frame(view)
    comparison = view.comparison.result

    assert list(frame.columns) == ["Portfolio", DEMO_BENCHMARK]
    assert frame.iloc[0].tolist() == pytest.approx([0.0, 0.0], rel=1e-9, abs=1e-12)
    assert not frame.isna().any().any()
    window = view.analysis.context.performance_window
    assert frame.index[0].date() == window.start
    assert frame.index[-1].date() == window.end
    assert len(frame) == window.sessions
    assert frame["Portfolio"].iloc[-1] == pytest.approx(
        comparison.portfolio_performance.total_return * 100, rel=1e-9, abs=1e-12
    )
    assert frame[DEMO_BENCHMARK].iloc[-1] == pytest.approx(
        comparison.benchmark_performance.total_return * 100, rel=1e-9, abs=1e-12
    )


def test_drawdown_series_bottoms_at_the_engines_max_drawdown():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    series = drawdown_percent_series(view)
    assert series.iloc[0] == pytest.approx(0.0, rel=1e-9, abs=1e-12)
    assert series.max() <= 0.0
    assert series.min() == pytest.approx(
        view.comparison.result.portfolio_performance.max_drawdown * 100, rel=1e-9, abs=1e-12
    )


def test_risk_contribution_frame_matches_engine_weights_and_sums_to_one():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    frame = risk_contribution_frame(view)
    positions = view.analysis.result.valuation.positions
    contributions = view.analysis.result.risk.risk_contributions
    assert frame["Ticker"].tolist() == [p.ticker for p in positions]
    assert frame["Weight"].tolist() == pytest.approx(
        [p.weight for p in positions], rel=1e-9, abs=1e-12
    )
    assert frame["Risk contribution"].tolist() == pytest.approx(
        [contributions[p.ticker] for p in positions], rel=1e-9, abs=1e-12
    )
    assert frame["Risk contribution"].sum() == pytest.approx(1.0, rel=1e-9, abs=1e-12)


def test_holdings_are_not_modified():
    holdings = _demo_holdings()
    before = [(h.ticker, str(h.shares)) for h in holdings]
    load_risk(holdings, "demo", _service(SyntheticProvider()), 3, NOW)
    assert [(h.ticker, str(h.shares)) for h in holdings] == before


def test_default_lookback_is_three_years_with_one_three_five_available():
    assert DEFAULT_LOOKBACK == "3y"
    assert LOOKBACKS == {"1y": 1, "3y": 3, "5y": 5}


def test_window_lines_state_the_actual_dates():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 1, NOW)
    context = view.analysis.context
    text = " ".join(window_lines(view))
    assert context.valuation_session.isoformat() in text
    assert context.risk_window.start.isoformat() in text
    assert context.risk_window.end.isoformat() in text
    assert context.performance_window.start.isoformat() in text
    assert hypothetical_label(view).startswith("Hypothetical: today's weights, held constant")
    assert context.performance_window.end.isoformat() in hypothetical_label(view)


# --- shortened windows and unavailable performance ----------------------------------------------


def test_short_history_ticker_shortens_the_window_and_says_why():
    class LateListing(WobbleProvider):
        def get_series(self, ticker, start, end):
            if ticker == "NEW.DEMO":
                start = max(start, LATEST - timedelta(days=400))
            return super().get_series(ticker, start, end)

    holdings = [Holding(ticker="OLD.DEMO", shares="10"), Holding(ticker="NEW.DEMO", shares="10")]
    view = load_risk(holdings, "demo", _service(LateListing()), 5, NOW)
    codes = [w.code for w in all_warnings(view)]
    assert "WINDOW_SHORTENED" in codes
    start = view.analysis.context.risk_window.start
    assert start > LATEST - timedelta(days=365 * 2)


def test_unavailable_performance_is_explained_and_risk_results_are_kept():
    # A missing bar 10 sessions before the end leaves a continuous run shorter than 60 sessions.
    gap = consecutive_sessions(LATEST - timedelta(days=30), LATEST)[-11]
    holdings = [Holding(ticker="AAA.DEMO", shares="10"), Holding(ticker="BBB.DEMO", shares="5")]
    view = load_risk(holdings, "demo", _service(WobbleProvider(skip={"AAA.DEMO": gap})), 3, NOW)

    assert view.analysis.context.performance_window is None
    assert view.analysis.context.risk_window is not None
    assert view.analysis.result.performance is None
    assert "PERFORMANCE_UNAVAILABLE" in [w.code for w in all_warnings(view)]
    assert growth_percent_frame(view) is None
    assert drawdown_percent_series(view) is None
    assert hypothetical_label(view) is None
    assert "unavailable" in " ".join(window_lines(view))
    rows = {r.label: r for r in metric_rows(view)}
    assert rows["Total return"].portfolio == "n/a"
    assert rows["Annualized volatility"].portfolio != "n/a"
    assert risk_contribution_frame(view) is not None
    assert view.analysis.result.risk.volatility > 0


# --- the tab, run headless in demo mode ---------------------------------------------------------


def _app_with_sample(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    replace_with_sample(app.session_state["holdings_store"], "demo")
    app.run()
    assert not app.exception
    return app


def test_risk_tab_labels_say_hypothetical_and_positions_and_disclose_exclusions(monkeypatch):
    app = _app_with_sample(monkeypatch)
    captions = " ".join(c.value for c in app.caption)
    subheaders = " ".join(s.value for s in app.subheader)

    assert ASSUMPTIONS_NOTE in captions
    assert "no fees or taxes" in captions
    assert "held constant and rebalanced daily" in captions
    assert CONCENTRATION_NOTE in captions
    assert "ETF overlap and sector exposure are not included" in captions
    assert "Hypothetical" in subheaders
    assert "Position concentration" in subheaders
    assert (
        "Hypothetical: today's weights, held constant and rebalanced daily, applied to" in captions
    )
    assert [r.label for r in app.radio if r.label == "Lookback"]
    lookback = next(r for r in app.radio if r.label == "Lookback")
    assert lookback.value == "3y"
    assert lookback.options == ["1y", "3y", "5y"]


def test_risk_tab_numbers_equal_the_data_layer(monkeypatch, frozen_now):
    app = _app_with_sample(monkeypatch)
    store = app.session_state["holdings_store"]
    now = frozen_now
    service = MarketDataService(SyntheticProvider(), PriceCache(_engine()), clock=lambda: now)
    view = load_risk(store.list_holdings(), "demo", service, 3, now)
    shown = {m.label: m.value for m in app.metric}
    for row in metric_rows(view):
        assert shown[row.label] == row.portfolio
    for name, value in concentration_rows(view):
        assert shown[name] == value


def test_risk_tab_without_holdings_asks_for_holdings(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=30).run()
    assert any("see the risk analysis" in i.value for i in app.info)


def test_session_store_is_untouched_by_the_tab(monkeypatch):
    app = _app_with_sample(monkeypatch)
    store: SessionHoldingsStore = app.session_state["holdings_store"]
    before = [(h.ticker, str(h.shares), h.id) for h in store.list_holdings()]
    app.run()
    assert [(h.ticker, str(h.shares), h.id) for h in store.list_holdings()] == before


# --- display formatting and provenance ----------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (0.123456, "12.3%"),
        (-0.04449, "-4.4%"),
        (-0.0451, "-4.5%"),
        (0.0, "0.0%"),
        (1.0, "100.0%"),
        (None, "n/a"),
    ],
)
def test_percent_cards_show_one_decimal_place(value, shown):
    assert pct(value) == shown


def test_beta_and_correlation_keep_two_decimals():
    assert number(0.98765) == "0.99"
    assert number(None) == "n/a"


def test_rounding_is_display_only_and_every_percent_card_has_one_decimal():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    comparison = view.comparison.result
    performance = comparison.portfolio_performance
    rows = {r.label: r for r in metric_rows(view)}

    for row in metric_rows(view):
        for text in (row.portfolio, row.benchmark):
            if text is not None and row.label not in ("Beta vs benchmark", "Correlation"):
                assert re.fullmatch(r"-?\d+\.\d%", text), (row.label, text)
    # Each shown value is within half a display unit of the unrounded engine value.
    assert float(rows["Total return"].portfolio.rstrip("%")) / 100 == pytest.approx(
        performance.total_return, abs=0.0005
    )
    assert float(rows["Annualized volatility"].portfolio.rstrip("%")) / 100 == pytest.approx(
        comparison.portfolio_volatility, abs=0.0005
    )
    # The engine objects still hold full precision.
    assert performance.total_return != round(performance.total_return, 3)


def test_provenance_line_in_demo_mode_is_explicitly_synthetic_and_dated():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    assert data_dates(view) == "2026-10-20"  # the injected service clock's fetch date
    assert provenance_line(view, "demo") == "Data version 2026-10-20 · Synthetic demo data"


def test_provenance_line_in_local_mode_names_yahoo_and_is_not_labelled_synthetic():
    view = load_risk(_demo_holdings(), "demo", _service(SyntheticProvider()), 3, NOW)
    line = provenance_line(view, "local")
    assert line == (
        "Data version 2026-10-20 · Data: Yahoo Finance via yfinance (unofficial, personal use)"
    )
    assert "ynthetic" not in line


def test_risk_tab_shows_source_synthetic_label_and_fetch_date(monkeypatch, frozen_now):
    app = _app_with_sample(monkeypatch)
    captions = [c.value for c in app.tabs[1].caption]
    today = frozen_now.date().isoformat()
    assert f"Data version {today} · Synthetic demo data" in captions


def test_risk_tab_percent_cards_display_one_decimal_place(monkeypatch):
    app = _app_with_sample(monkeypatch)
    shown = {m.label: m.value for m in app.tabs[1].metric}
    for label in ("Annualized volatility", "Total return", "Annualized return", "Max drawdown"):
        assert re.fullmatch(r"-?\d+\.\d%", shown[label]), (label, shown[label])
    assert re.fullmatch(r"\d+\.\d%", shown["Largest position"])
    assert re.fullmatch(r"\d+\.\d%", shown["Top-3 positions"])
    assert re.fullmatch(r"-?\d+\.\d\d", shown["Beta vs benchmark"])
    assert re.fullmatch(r"\d+\.\d{4}", shown["HHI (position concentration)"])
