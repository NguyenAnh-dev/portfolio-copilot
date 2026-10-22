"""The Risk tab's rendered Plotly traces and its local-mode page, on a small synthetic example whose
expected values are worked out by hand from the price rules below. Fully offline."""

import base64
import json
import socket
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import streamlit as st
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

import components.risk as risk_component
import overview_data
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService
from copilot.validation import LocalTickerValidator
from risk_data import NEGATIVE_RC_NOTE, pct
from storage import sqlite_engine

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)
LATEST = latest_completed_session(NOW)
APPROX = {"rel": 1e-9, "abs": 1e-12}

# The app runs on the frozen test clock (clock_support.FROZEN_NOW), never the real date.
pytestmark = pytest.mark.usefixtures("frozen_now")

# Price rules. Let k be a session's distance from LATEST in sessions (0 on LATEST). A ticker closes
# at its first price when k is even and at its second price when k is odd.
#
#   AAA: 100 / 110    BBB: 50 / 40    SPY and IDX.DEMO: 200 / 210
#
# Holdings: 1 share of AAA and 2 of BBB. On LATEST (k = 0) they are worth 100 and 100, so both
# weights are exactly 1/2.
PRICES = {
    "AAA": (100, 110),
    "BBB": (50, 40),
    "SPY": (200, 210),
    "IDX.DEMO": (200, 210),
}
SHARES = {"AAA": 1, "BBB": 2}
WEIGHT = Fraction(1, 2)

# The default lookback is 3 years, so the performance window runs from 2023-10-20 (a session)
# to LATEST with every session priced.
WINDOW = consecutive_sessions(date(2023, 10, 20), LATEST)
_ALL_SESSIONS = consecutive_sessions(date(2023, 1, 3), date(2027, 6, 30))
_POSITION = {session: i for i, session in enumerate(_ALL_SESSIONS)}


def _close(ticker: str, session: date) -> Fraction:
    distance = _POSITION[LATEST] - _POSITION[session]
    return Fraction(PRICES[ticker][distance % 2])


class RuleProvider:
    """Closes follow the rules above, so the example never depends on the calendar's date."""

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        closes = [float(_close(ticker, s)) for s in sessions]
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="rule-based test data", data=frame)


def _service():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    return MarketDataService(RuleProvider(), PriceCache(engine), clock=lambda: NOW)


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


# --- expected values worked out from the rules, not read from the engine ------------------------


def _growth() -> list[Fraction]:
    """V_0 = 1, V_t = V_{t-1} (1 + sum of w_i r_i,t) with w = 1/2, r the simple price change."""
    growth = [Fraction(1)]
    for previous, current in zip(WINDOW, WINDOW[1:], strict=False):
        day = sum(WEIGHT * (_close(t, current) / _close(t, previous) - 1) for t in SHARES)
        growth.append(growth[-1] * (1 + day))
    return growth


def _portfolio_percent() -> list[float]:
    return [float((v - 1) * 100) for v in _growth()]


def _benchmark_percent(ticker: str) -> list[float]:
    return [float((_close(ticker, s) / _close(ticker, WINDOW[0]) - 1) * 100) for s in WINDOW]


def _drawdown_percent() -> list[float]:
    peak, values = Fraction(0), []
    for v in _growth():
        peak = max(peak, v)
        values.append(float((v / peak - 1) * 100))
    return values


# Every return is one of two values, set by the parity of k. Then cov(r_i, r_p) / var(r_p) is
# (r_i,even - r_i,odd) / (r_p,even - r_p,odd) for any window, so with w = 1/2:
#   r_AAA: -1/11 (even), +1/10 (odd)    r_BBB: +1/4 (even), -1/5 (odd)
#   r_p:   1/2 (-1/11 + 1/4) = 7/88 (even),  1/2 (1/10 - 1/5) = -1/20 (odd)
#   RC_AAA = 1/2 (-21/110) / (57/440) = -14/19      RC_BBB = 1/2 (9/20) / (57/440) = 33/19
RC = {"AAA": Fraction(-14, 19), "BBB": Fraction(33, 19)}


# --- reading the rendered figures ---------------------------------------------------------------


def _values(raw) -> list:
    if isinstance(raw, dict) and "bdata" in raw:
        return np.frombuffer(base64.b64decode(raw["bdata"]), dtype=np.dtype(raw["dtype"])).tolist()
    return list(raw)


def _figures(app) -> list[dict]:
    """The Risk tab's charts in page order: cumulative return, drawdown, risk contribution."""
    return [json.loads(chart.proto.spec) for chart in app.tabs[1].get("plotly_chart")]


def _traces(figure: dict) -> dict[str, dict]:
    return {t["name"]: t for t in figure["data"]}


def _dates(trace: dict) -> list[str]:
    return [x[:10] for x in trace["x"]]


@pytest.fixture
def offline(monkeypatch):
    real_connect = socket.socket.connect

    def refuse_remote(sock, address, *args, **kwargs):
        # Loopback is allowed because asyncio and Streamlit's test runner use it internally.
        if not (isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1")):
            raise AssertionError(f"network access in an offline test: {address!r}")
        return real_connect(sock, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", refuse_remote)
    monkeypatch.setattr(overview_data, "build_market_service", lambda mode, factory: _service())
    monkeypatch.setattr(risk_component, "datetime", FixedClock)


def _demo_app(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    store = SessionHoldingsStore()
    store.replace_holdings([Holding(ticker=t, shares=str(n)) for t, n in SHARES.items()])
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.session_state["holdings_store"] = store
    app.run()
    assert not app.exception
    return app


# --- the demo-mode charts ---------------------------------------------------------------------


def test_growth_chart_has_named_portfolio_and_benchmark_traces_on_the_window_dates(
    offline, monkeypatch
):
    figure = _figures(_demo_app(monkeypatch))[0]
    traces = _traces(figure)

    assert [t["name"] for t in figure["data"]] == ["Portfolio", "IDX.DEMO"]
    expected_dates = [s.isoformat() for s in WINDOW]
    assert _dates(traces["Portfolio"]) == expected_dates
    assert _dates(traces["IDX.DEMO"]) == expected_dates
    assert figure["layout"]["yaxis"]["title"]["text"] == "Cumulative return (%)"


def test_growth_chart_values_are_cumulative_percentages_from_zero(offline, monkeypatch):
    traces = _traces(_figures(_demo_app(monkeypatch))[0])
    portfolio = _values(traces["Portfolio"]["y"])
    benchmark = _values(traces["IDX.DEMO"]["y"])

    assert portfolio[0] == pytest.approx(0.0, **APPROX)
    assert benchmark[0] == pytest.approx(0.0, **APPROX)
    assert portfolio == pytest.approx(_portfolio_percent(), **APPROX)
    assert benchmark == pytest.approx(_benchmark_percent("IDX.DEMO"), **APPROX)


def test_drawdown_chart_is_the_fall_from_the_running_peak_in_percent(offline, monkeypatch):
    figure = _figures(_demo_app(monkeypatch))[1]
    [trace] = figure["data"]
    values = _values(trace["y"])

    assert trace["name"] == "Drawdown"
    assert _dates(trace) == [s.isoformat() for s in WINDOW]
    assert values == pytest.approx(_drawdown_percent(), **APPROX)
    assert min(values) < -4.0  # an odd day costs 1/20 of the value, so the example does draw down
    assert figure["layout"]["yaxis"]["title"]["text"] == "Drawdown (%)"


def test_risk_contribution_chart_pairs_each_weight_with_its_contribution(offline, monkeypatch):
    figure = _figures(_demo_app(monkeypatch))[2]
    traces = _traces(figure)

    assert [t["name"] for t in figure["data"]] == ["Weight", "Risk contribution"]
    assert traces["Weight"]["x"] == ["AAA", "BBB"]
    assert traces["Risk contribution"]["x"] == ["AAA", "BBB"]
    assert _values(traces["Weight"]["y"]) == pytest.approx([50.0, 50.0], **APPROX)
    assert _values(traces["Risk contribution"]["y"]) == pytest.approx(
        [float(RC["AAA"] * 100), float(RC["BBB"] * 100)], **APPROX
    )
    assert sum(_values(traces["Risk contribution"]["y"])) == pytest.approx(100.0, **APPROX)
    assert figure["layout"]["barmode"] == "group"


def test_a_negative_risk_contribution_is_shown_and_explained(offline, monkeypatch):
    app = _demo_app(monkeypatch)
    assert NEGATIVE_RC_NOTE in [c.value for c in app.tabs[1].caption]


# --- local mode, offline ----------------------------------------------------------------------


class _NoListings:
    def get_info(self, ticker):
        raise AssertionError("no listing lookups in this test")


def _local_app(monkeypatch, tmp_path):
    db_path = tmp_path / "data" / "portfolio.db"
    repository = HoldingsRepository(sqlite_engine(db_path))
    for ticker, shares in SHARES.items():
        repository.add_holding(Holding(ticker=ticker, shares=str(shares)))
    monkeypatch.setenv("APP_MODE", "local")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr(
        "validator_wiring.build_ticker_validator",
        lambda app_mode, engine_factory: LocalTickerValidator(_NoListings()),
    )
    st.cache_resource.clear()
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    assert not app.exception
    return app


def test_local_mode_risk_tab_uses_spy_in_the_portfolio_units_with_the_local_source_label(
    offline, monkeypatch, tmp_path
):
    app = _local_app(monkeypatch, tmp_path)
    try:
        figure = _figures(app)[0]
        traces = _traces(figure)
        assert [t["name"] for t in figure["data"]] == ["Portfolio", "SPY"]
        assert (
            _dates(traces["SPY"]) == _dates(traces["Portfolio"]) == [s.isoformat() for s in WINDOW]
        )
        assert _values(traces["Portfolio"]["y"]) == pytest.approx(_portfolio_percent(), **APPROX)
        assert _values(traces["SPY"]["y"]) == pytest.approx(_benchmark_percent("SPY"), **APPROX)
        assert figure["layout"]["yaxis"]["title"]["text"] == "Cumulative return (%)"

        captions = [c.value for c in app.tabs[1].caption]
        assert (
            "Data version 2026-10-20 · Data: Yahoo Finance via yfinance (unofficial, personal use)"
            in captions
        )
        assert not any("Synthetic demo data" in c for c in captions)
        spy_total = _benchmark_percent("SPY")[-1] / 100
        assert f"Benchmark SPY: {pct(spy_total)}" in captions
        total_return = [m for m in app.tabs[1].metric if m.label == "Total return"]
        assert total_return[0].value == pct(float(_growth()[-1] - 1))
        assert any("Benchmark SPY: " in c and c.endswith("%") for c in captions)
    finally:
        st.cache_resource.clear()
