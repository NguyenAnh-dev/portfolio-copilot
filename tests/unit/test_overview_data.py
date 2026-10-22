import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.engine.alignment import DataUnavailable
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider
from overview_data import (
    DEMO_BENCHMARK,
    LOCAL_BENCHMARK,
    OVERVIEW_SESSIONS,
    benchmark_for_mode,
    build_market_service,
    load_valuation,
    source_label,
)
from sample_portfolios import DEMO_SAMPLE, replace_with_sample

NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)  # after the close of Tuesday 2026-10-20
LATEST = latest_completed_session(NOW)

# The app runs on the frozen test clock (clock_support.FROZEN_NOW), never the real date.
pytestmark = pytest.mark.usefixtures("frozen_now")
PRICES = {"AAA": 50.0, "BBB": 100.0, LOCAL_BENCHMARK: 10.0}


class ConstantPriceProvider:
    """Synthetic, constant close per ticker. `last_available[ticker]` ends that ticker's history."""

    def __init__(self, last_available=None):
        self.calls = []
        self.last_available = last_available or {}

    def get_series(self, ticker, start, end):
        self.calls.append((ticker, start, end))
        end = min(end, self.last_available.get(ticker, end))
        sessions = consecutive_sessions(start, end)
        closes = [PRICES[ticker]] * len(sessions)
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="fake", data=frame)


def _service(provider, tmp_path):
    cache = PriceCache(f"sqlite:///{tmp_path / 'cache.sqlite'}")
    return MarketDataService(provider, cache, clock=lambda: NOW)


def _holdings():
    return [Holding(ticker="AAA", shares="10"), Holding(ticker="BBB", shares="5")]


def _sessions_before_latest(n):
    return consecutive_sessions(LATEST - timedelta(days=40), LATEST)[-1 - n]


def test_valuation_matches_hand_computation(tmp_path):
    # AAA 10 x 50 = 500, BBB 5 x 100 = 500: total 1000, weights 0.5 / 0.5.
    result = load_valuation(_holdings(), "local", _service(ConstantPriceProvider(), tmp_path), NOW)
    valuation = result.result
    assert valuation.session == LATEST
    assert valuation.total_value == pytest.approx(1000.0, rel=1e-12)
    assert [p.ticker for p in valuation.positions] == ["AAA", "BBB"]
    assert [p.value for p in valuation.positions] == pytest.approx([500.0, 500.0], rel=1e-12)
    assert [p.weight for p in valuation.positions] == pytest.approx([0.5, 0.5], rel=1e-12)
    assert result.warnings == ()
    assert result.context.benchmark == LOCAL_BENCHMARK


def test_fetches_exactly_the_last_15_sessions_for_holdings_and_benchmark(tmp_path):
    provider = ConstantPriceProvider()
    load_valuation(_holdings(), "local", _service(provider, tmp_path), NOW)
    expected_start = consecutive_sessions(LATEST - timedelta(days=40), LATEST)[-OVERVIEW_SESSIONS]
    assert sorted(t for t, _, _ in provider.calls) == ["AAA", "BBB", LOCAL_BENCHMARK]
    assert {(s, e) for _, s, e in provider.calls} == {(expected_start, LATEST)}
    assert len(consecutive_sessions(expected_start, LATEST)) == OVERVIEW_SESSIONS


def test_a_benchmark_already_held_is_fetched_once(tmp_path):
    provider = ConstantPriceProvider()
    holdings = [Holding(ticker="AAA", shares="1"), Holding(ticker=LOCAL_BENCHMARK, shares="1")]
    load_valuation(holdings, "local", _service(provider, tmp_path), NOW)
    assert sorted(t for t, _, _ in provider.calls) == ["AAA", LOCAL_BENCHMARK]


@pytest.mark.parametrize("age", [1, 3, 5])
def test_valuation_1_to_5_sessions_old_is_used_with_a_warning(tmp_path, age):
    stale = _sessions_before_latest(age)
    provider = ConstantPriceProvider(last_available={LOCAL_BENCHMARK: stale})
    result = load_valuation(_holdings(), "local", _service(provider, tmp_path), NOW)
    assert result.result.session == stale
    assert [w.code for w in result.warnings] == ["VALUATION_SESSION_FALLBACK"]


def test_valuation_6_sessions_old_is_data_unavailable_despite_older_bars_in_the_window(tmp_path):
    stale = _sessions_before_latest(6)
    provider = ConstantPriceProvider(last_available={LOCAL_BENCHMARK: stale})
    service = _service(provider, tmp_path)
    with pytest.raises(DataUnavailable):
        load_valuation(_holdings(), "local", service, NOW)
    # The 15-session window did contain common bars, so the window itself did not widen the rule.
    assert stale in consecutive_sessions(provider.calls[0][1], LATEST)


def test_saved_holdings_are_not_modified(tmp_path):
    holdings = _holdings()
    before = [(h.ticker, h.shares) for h in holdings]
    load_valuation(holdings, "local", _service(ConstantPriceProvider(), tmp_path), NOW)
    assert [(h.ticker, h.shares) for h in holdings] == before


def test_mode_benchmark_and_source_label():
    assert benchmark_for_mode("local") == "SPY"
    assert benchmark_for_mode("demo") == DEMO_BENCHMARK == "IDX.DEMO"
    assert source_label("demo") == "Synthetic demo data"
    assert "Yahoo Finance via yfinance" in source_label("local")


def test_demo_service_values_the_demo_sample_offline():
    def no_local_engine():
        raise AssertionError("demo mode must not touch the local database")

    service = build_market_service("demo", no_local_engine)
    holdings = [Holding(ticker=t, shares=s) for t, s in DEMO_SAMPLE.positions]
    result = load_valuation(holdings, "demo", service, NOW)
    valuation = result.result
    assert result.context.benchmark == DEMO_BENCHMARK
    assert {d.ticker for d in result.context.data_version} == {
        *(t for t, _ in DEMO_SAMPLE.positions),
        DEMO_BENCHMARK,
    }
    assert sum(p.value for p in valuation.positions) == pytest.approx(
        valuation.total_value, rel=1e-12
    )
    assert sum(p.weight for p in valuation.positions) == pytest.approx(1.0, rel=1e-12)
    # Each price is the synthetic raw close on the valuation session.
    provider = SyntheticProvider()
    for p in valuation.positions:
        frame = provider.get_series(p.ticker, valuation.session, valuation.session).to_frame()
        assert p.price == pytest.approx(frame["close"].iloc[0], rel=1e-9, abs=1e-12)
    assert valuation.session <= date(2026, 10, 20)


# --- the Overview tab, rendered headless ---------------------------------------------------------

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


def _demo_app(monkeypatch, store):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.session_state["holdings_store"] = store
    return app.run()


def test_overview_tab_shows_total_session_source_and_table(monkeypatch):
    store = SessionHoldingsStore()
    replace_with_sample(store, "demo")
    app = _demo_app(monkeypatch, store)
    assert not app.exception and not app.error
    [metric] = app.tabs[0].metric
    assert metric.label == "Total value (USD)"
    captions = " ".join(c.value for c in app.caption)
    assert "Valuation session" in captions and "Synthetic demo data" in captions
    assert "IDX.DEMO" in captions
    [table] = [d.value for d in app.dataframe if "Weight" in d.value.columns]
    assert sorted(table["Ticker"]) == sorted(t for t, _ in DEMO_SAMPLE.positions)
    # Each weight is rounded to 0.1%, so the displayed weights may miss 100% by 0.05% per row.
    shown_weights = [float(w.rstrip("%")) for w in table["Weight"]]
    assert all(w.count(".") == 1 and len(w.split(".")[1]) == 2 for w in table["Weight"])
    assert sum(shown_weights) == pytest.approx(100.0, abs=0.05 * len(table))
    total = sum(float(v.replace(",", "")) for v in table["Value"])
    assert float(metric.value.replace(",", "")) == pytest.approx(total, abs=0.05 * len(table))


def test_overview_tab_with_no_holdings_asks_for_holdings(monkeypatch):
    app = _demo_app(monkeypatch, SessionHoldingsStore())
    assert not app.exception and not app.error
    assert not app.metric
    assert any("Add holdings" in i.value for i in app.info)


def test_overview_tab_charts_the_same_ticker_value_pairs_as_the_table(monkeypatch):
    store = SessionHoldingsStore()
    replace_with_sample(store, "demo")
    app = _demo_app(monkeypatch, store)
    [chart] = app.tabs[0].get("plotly_chart")
    [trace] = json.loads(chart.proto.spec)["data"]
    [table] = [d.value for d in app.dataframe if "Weight" in d.value.columns]
    shown = {
        t: float(v.replace(",", "")) for t, v in zip(table["Ticker"], table["Value"], strict=True)
    }
    charted = dict(zip(trace["labels"], trace["values"], strict=True))
    assert set(charted) == set(shown)
    for ticker, value in charted.items():
        assert value == pytest.approx(shown[ticker], abs=0.005)


UNREPRESENTABLE_SHARES = "1" + "0" * 400  # a valid share count whose value overflows float64


def test_unrepresentable_share_count_is_a_valuation_error_not_a_crash(monkeypatch):
    holding = Holding(ticker="EVCO.DEMO", shares=UNREPRESENTABLE_SHARES)  # accepted by Holding
    service = build_market_service("demo", None)
    with pytest.raises(ValueError, match="not representable"):
        load_valuation([holding], "demo", service, NOW)

    store = SessionHoldingsStore()
    store.add_holding(holding)
    app = _demo_app(monkeypatch, store)
    assert not app.exception
    assert any(
        "could not be valued" in e.value and "not representable" in e.value for e in app.error
    )
    assert not app.metric
    assert not [d for d in app.dataframe if "Weight" in d.value.columns]
    assert not app.get("plotly_chart")


def test_weight_column_shows_one_decimal_place_without_changing_the_weight():
    from decimal import Decimal

    from components.overview import _table
    from copilot.engine.valuation import PositionValue, Valuation

    positions = (
        PositionValue("AAA", Decimal("1"), 1.0, 40.6, 0.0406),
        PositionValue("BBB", Decimal("1"), 1.0, 959.4, 0.9594),
    )
    valuation = Valuation(date(2026, 10, 19), 1000.0, positions)
    assert list(_table(valuation)["Weight"]) == ["4.1%", "95.9%"]
    assert [p.weight for p in valuation.positions] == pytest.approx(
        [0.0406, 0.9594], rel=1e-9, abs=1e-12
    )
