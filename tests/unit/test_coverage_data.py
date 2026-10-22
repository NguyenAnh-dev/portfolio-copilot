"""Task 4.3: the coverage panel shows the engine's windows, counts, dropped observations, warnings
and data version. Prices are fully synthetic; expected counts are worked out from the XNYS calendar
and the gap positions, not read back from the code under test."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from clock_support import FROZEN_NOW
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

import overview_data
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.engine.alignment import (
    DATA_QUALITY,
    DROPPED_OBSERVATIONS,
    PERFORMANCE_SUBWINDOW,
    PERFORMANCE_UNAVAILABLE,
    WINDOW_SHORTENED,
)
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider
from coverage_data import (
    PERFORMANCE_UNAVAILABLE_TEXT,
    context_lines,
    data_version_rows,
    lookback_label,
    other_warnings,
    performance_window_summary,
    risk_window_summary,
    ticker_coverage_rows,
    window_warnings,
)
from risk_data import LOOKBACKS, load_risk
from sample_portfolios import DEMO_SAMPLE

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)
LATEST = latest_completed_session(NOW)
COVERAGE_TAB = 2

# The app runs on the frozen test clock (clock_support.FROZEN_NOW), never the real date.
pytestmark = pytest.mark.usefixtures("frozen_now")


class GapProvider:
    """Synthetic closes that change every session. `skip[ticker]` lists sessions with no bar;
    `first[ticker]` is the first session a ticker has a bar on (a late listing)."""

    def __init__(self, skip=None, first=None):
        self.skip = skip or {}
        self.first = first or {}

    def get_series(self, ticker, start, end):
        start = max(start, self.first.get(ticker, start))
        sessions = consecutive_sessions(start, end)
        phase = sum(map(ord, ticker))
        closes = [50 + 5 * np.sin(i / 7 + phase) + i * 0.01 for i in range(len(sessions))]
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        frame = frame.drop([pd.Timestamp(d) for d in self.skip.get(ticker, [])], errors="ignore")
        return PriceSeries(ticker=ticker, source="fake", data=frame)


def _service(provider, clock=lambda: NOW):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    return MarketDataService(provider, PriceCache(engine), clock=clock)


def _holdings():
    return [Holding(ticker="AAA.DEMO", shares="10"), Holding(ticker="BBB.DEMO", shares="5")]


def _sessions_up_to_latest():
    return consecutive_sessions(LATEST - timedelta(days=2000), LATEST)


# --- late listing: both windows are truncated, and the panel says why --------------------------


def test_late_listing_truncates_both_windows_and_explains_it():
    base = consecutive_sessions(LATEST - timedelta(days=400), LATEST)[0]
    after_base = consecutive_sessions(base, LATEST)  # base price session through the last
    provider = GapProvider(first={"BBB.DEMO": base})
    view = load_risk(_holdings(), "demo", _service(provider), 5, NOW)

    risk = risk_window_summary(view)
    assert risk.dates == f"{after_base[1]} to {LATEST}"  # first return needs the base price
    assert risk.count == f"{len(after_base) - 1} daily return observations"

    performance = performance_window_summary(view)
    assert performance.dates == f"{base} to {LATEST}"
    assert performance.count.startswith(f"{len(after_base)} price sessions")

    notes = window_warnings(view)
    assert WINDOW_SHORTENED in [w.code for w in notes]
    assert any("BBB.DEMO" in w.message and str(base) in w.message for w in notes)

    rows = {r.ticker: r for r in ticker_coverage_rows(view)}
    assert rows["BBB.DEMO"].dropped_returns == 0
    assert rows["AAA.DEMO"].dropped_returns == 0
    assert rows["AAA.DEMO"].candidate_returns == len(after_base) - 1
    assert not any(r.over_threshold for r in rows.values())


# --- internal gap: the windows differ and each has its own reason -------------------------------


def test_internal_gap_gives_separate_windows_and_dropped_returns():
    sessions = _sessions_up_to_latest()
    gap = sessions[-200]
    run = sessions[-199:]  # the continuous run after the gap, base price included
    view = load_risk(_holdings(), "demo", _service(GapProvider(skip={"AAA.DEMO": [gap]})), 3, NOW)

    performance = performance_window_summary(view)
    assert performance.dates == f"{run[0]} to {LATEST}"
    assert performance.count.startswith(f"{len(run)} price sessions")

    risk = risk_window_summary(view)
    assert risk.dates.endswith(f"to {LATEST}")
    assert risk.dates != performance.dates

    rows = {r.ticker: r for r in ticker_coverage_rows(view)}
    # The return into the gap and the return out of it are dropped; BBB and the benchmark keep all.
    assert rows["AAA.DEMO"].dropped_returns == 2
    assert rows["AAA.DEMO"].valid_returns + 2 == rows["AAA.DEMO"].candidate_returns
    assert rows["BBB.DEMO"].dropped_returns == 0
    assert rows["IDX.DEMO"].dropped_returns == 0
    assert rows["IDX.DEMO"].role == "Benchmark"
    assert rows["AAA.DEMO"].role == "Holding"
    assert rows["AAA.DEMO"].dropped_share == f"{2 / rows['AAA.DEMO'].candidate_returns:.1%}"
    assert not rows["AAA.DEMO"].over_threshold

    # Independent of the engine: the 3-year window is the XNYS sessions from the same calendar date
    # three years before the valuation session through it. Its first session is the base price, so
    # every later session is a candidate return; the isolated gap removes exactly two of them.
    window = consecutive_sessions(LATEST.replace(year=LATEST.year - 3), LATEST)
    candidates = len(window) - 1
    assert candidates == 751
    assert rows["AAA.DEMO"].candidate_returns == candidates
    assert rows["AAA.DEMO"].valid_returns == candidates - 2
    assert candidates - 2 == 749
    assert risk.count == f"{candidates - 2} daily return observations"
    assert risk.dates == f"{window[1]} to {LATEST}"

    note = next(w for w in window_warnings(view) if w.code == PERFORMANCE_SUBWINDOW)
    assert "AAA.DEMO" in note.message and str(gap) in note.message
    dropped = next(w for w in other_warnings(view) if w.code == DROPPED_OBSERVATIONS)
    assert "AAA.DEMO 2" in dropped.message


def test_more_than_two_percent_dropped_is_flagged_and_matches_the_engine_warning():
    sessions = _sessions_up_to_latest()
    gaps = [sessions[-100], sessions[-120], sessions[-140]]  # isolated: 2 dropped returns each
    view = load_risk(_holdings(), "demo", _service(GapProvider(skip={"AAA.DEMO": gaps})), 1, NOW)

    rows = {r.ticker: r for r in ticker_coverage_rows(view)}
    assert rows["AAA.DEMO"].dropped_returns == 6
    assert rows["AAA.DEMO"].over_threshold  # 6 of about 252 is more than 2%
    assert not rows["BBB.DEMO"].over_threshold
    quality = next(w for w in other_warnings(view) if w.code == DATA_QUALITY)
    assert "AAA.DEMO" in quality.message and "BBB.DEMO" not in quality.message


def test_unavailable_performance_is_kept_apart_from_the_risk_window():
    gap = _sessions_up_to_latest()[-11]  # leaves a continuous run of only 10 sessions
    view = load_risk(_holdings(), "demo", _service(GapProvider(skip={"AAA.DEMO": [gap]})), 3, NOW)

    performance = performance_window_summary(view)
    assert performance.dates == PERFORMANCE_UNAVAILABLE_TEXT
    assert performance.count == PERFORMANCE_UNAVAILABLE_TEXT
    risk = risk_window_summary(view)
    assert risk.dates != "n/a"
    assert risk.count.endswith("daily return observations")
    unavailable = next(w for w in window_warnings(view) if w.code == PERFORMANCE_UNAVAILABLE)
    assert "AAA.DEMO" in unavailable.message and str(gap) in unavailable.message


def test_full_history_has_no_window_notes_and_no_dropped_returns():
    view = load_risk(_holdings(), "demo", _service(GapProvider()), 3, NOW)
    assert window_warnings(view) == []
    assert all(r.dropped_returns == 0 for r in ticker_coverage_rows(view))
    assert risk_window_summary(view).dates.endswith(f"to {LATEST}")
    assert performance_window_summary(view).dates.endswith(f"to {LATEST}")


# --- provenance ---------------------------------------------------------------------------------


def test_data_version_rows_come_from_the_context_and_the_lines_name_the_session():
    view = load_risk(_holdings(), "demo", _service(GapProvider()), 3, NOW)
    rows = data_version_rows(view)
    versions = view.analysis.context.data_version
    assert [r.ticker for r in rows] == ["AAA.DEMO", "BBB.DEMO", "IDX.DEMO"]
    assert [r.fetch_id for r in rows] == [v.fetch_id for v in versions]
    assert {r.source for r in rows} == {"fake"}
    assert {r.fetched_at for r in rows} == {"2026-10-20 21:00:00 UTC"}

    lines = " ".join(context_lines(view, "demo"))
    assert f"Valuation session {view.analysis.context.valuation_session}" in lines
    assert "data version 2026-10-20" in lines
    assert "Synthetic demo data" in lines
    assert view.analysis.context.context_id in lines


def test_lookback_label_names_the_selection():
    assert lookback_label("5y") == "Coverage for the 5y lookback."


# --- the tab, run headless ----------------------------------------------------------------------


def _app(monkeypatch, provider=None, holdings=None):
    monkeypatch.setenv("APP_MODE", "demo")
    if provider is not None:
        monkeypatch.setattr(
            overview_data,
            "build_market_service",
            lambda app_mode, engine_factory: _service(provider, clock=lambda: FROZEN_NOW),
        )
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    store: SessionHoldingsStore = app.session_state["holdings_store"]
    for holding in holdings or [Holding(ticker=t, shares=s) for t, s in DEMO_SAMPLE.positions]:
        store.add_holding(holding)
    app.run()
    assert not app.exception
    return app


def test_tab_has_its_own_lookback_selector_defaulting_to_3y(monkeypatch):
    app = _app(monkeypatch)
    selector = next(r for r in app.radio if r.key == "coverage_lookback")
    assert selector.options == ["1y", "3y", "5y"]
    assert selector.value == "3y"
    assert {r.key for r in app.radio} >= {"risk_lookback", "coverage_lookback"}
    captions = [c.value for c in app.tabs[COVERAGE_TAB].caption]
    assert lookback_label("3y") in captions

    selector.set_value("1y").run()
    assert lookback_label("1y") in [c.value for c in app.tabs[COVERAGE_TAB].caption]
    risk_selector = next(r for r in app.radio if r.key == "risk_lookback")
    assert risk_selector.value == "3y"  # the Risk tab's own selector is untouched


def test_tab_shows_the_gap_windows_reasons_and_per_ticker_drops(monkeypatch):
    # The app runs on the frozen test clock, so the gap is placed from its latest completed session.
    latest = latest_completed_session(FROZEN_NOW)
    sessions = consecutive_sessions(latest - timedelta(days=2000), latest)
    gap = sessions[-200]
    provider = GapProvider(skip={"AAA.DEMO": [gap]})
    app = _app(monkeypatch, provider, _holdings())

    tab = app.tabs[COVERAGE_TAB]
    text = " ".join(
        [c.value for c in tab.caption]
        + [w.value for w in tab.warning]
        + [m.value for m in tab.markdown]
    )
    assert "Risk window" in text and "Performance window" in text
    assert f"{sessions[-199]} to {latest}" in text  # the performance window starts after the gap
    assert PERFORMANCE_SUBWINDOW in text
    assert str(gap) in text
    assert DROPPED_OBSERVATIONS in text

    [table] = [d.value for d in tab.dataframe if "Dropped returns" in d.value.columns]
    aaa = table[table["Ticker"] == "AAA.DEMO"].iloc[0]
    assert aaa["Dropped returns"] == 2
    assert aaa["Role"] == "Holding"
    assert table[table["Ticker"] == "IDX.DEMO"].iloc[0]["Role"] == "Benchmark"
    [versions] = [d.value for d in tab.dataframe if "Fetched at" in d.value.columns]
    assert list(versions["Ticker"]) == ["AAA.DEMO", "BBB.DEMO", "IDX.DEMO"]


def test_tab_without_holdings_asks_for_holdings(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=30).run()
    assert any("see data coverage" in i.value for i in app.tabs[COVERAGE_TAB].info)


def test_tab_does_not_change_saved_holdings(monkeypatch):
    app = _app(monkeypatch)
    store: SessionHoldingsStore = app.session_state["holdings_store"]
    before = [(h.ticker, str(h.shares), h.id) for h in store.list_holdings()]
    app.run()
    assert [(h.ticker, str(h.shares), h.id) for h in store.list_holdings()] == before


def test_every_lookback_loads_for_the_synthetic_demo_sample():
    holdings = [Holding(ticker=t, shares=s) for t, s in DEMO_SAMPLE.positions]
    service = _service(SyntheticProvider())
    for years in LOOKBACKS.values():
        view = load_risk(holdings, "demo", service, years, NOW)
        assert ticker_coverage_rows(view)
        assert risk_window_summary(view).dates != "n/a"
