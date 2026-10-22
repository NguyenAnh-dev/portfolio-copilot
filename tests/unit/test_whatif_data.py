from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from clock_support import FROZEN_NOW
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

import overview_data
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding, Trade
from copilot.engine.alignment import DataUnavailable
from copilot.engine.analysis import run_reallocation
from copilot.engine.reallocation import InvalidAmount, NotHeld
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries, SecurityInfo
from copilot.market_data.service import MarketDataService, VersionedInfo
from copilot.market_data.synthetic_provider import SUPPORTED_TICKERS, SyntheticProvider
from copilot.validation import LocalTickerValidator
from overview_data import DEMO_BENCHMARK
from risk_data import CONCENTRATION_NOTE, NEGATIVE_RC_NOTE
from sample_portfolios import DEMO_SAMPLE, replace_with_sample
from storage import sqlite_engine
from whatif_data import (
    AMOUNT_MODES,
    TradeInputError,
    build_trade,
    compare_rows,
    has_negative_risk_contribution,
    load_whatif,
    position_rows,
    provenance_line,
    scenario_warnings,
    trade_lines,
    window_lines,
)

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


class FlatProvider:
    """Fully synthetic: each ticker closes at one fixed price on every session."""

    def __init__(self, prices):
        self.prices = prices

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        closes = [self.prices[ticker]] * len(sessions)
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="fake", data=frame)


# EVCO 200 x 40 = 8000 and BOND 100 x 20 = 2000, total 10000. Selling half the EVCO (100 shares,
# 4000) buys 80 IDX at 50. After: EVCO 4000, BOND 2000, IDX 4000.
FLAT_PRICES = {"EVCO.DEMO": 40.0, "BOND.DEMO": 20.0, "IDX.DEMO": 50.0}


def _flat_holdings():
    return [Holding(ticker="EVCO.DEMO", shares="200"), Holding(ticker="BOND.DEMO", shares="100")]


def _half_evco():
    return build_trade("EVCO.DEMO", "IDX.DEMO", "fraction", "0.5")


def _flat_view():
    return load_whatif(
        _flat_holdings(), "demo", _service(FlatProvider(FLAT_PRICES)), _half_evco(), 3, NOW
    )


def _demo_holdings():
    return [Holding(ticker=t, shares=s) for t, s in DEMO_SAMPLE.positions]


def _by_label(rows):
    return {r.label: r for r in rows}


# --- hand-worked deltas ---------------------------------------------------------------------------


def test_selling_half_the_concentrated_holding_shows_the_hand_worked_deltas():
    rows = _by_label(compare_rows(_flat_view()))

    assert (rows["Portfolio value"].before, rows["Portfolio value"].after) == (
        "$10,000.00",
        "$10,000.00",
    )
    assert rows["Portfolio value"].change == "0.00"  # value is conserved
    # Largest position 8000/10000 -> 4000/10000.
    assert (rows["Largest position"].before, rows["Largest position"].after) == ("80.0%", "40.0%")
    assert rows["Largest position"].change == "-40.0 pp"
    # 1 / (0.8^2 + 0.2^2) = 1.4706 -> 1 / (0.4^2 + 0.2^2 + 0.4^2) = 2.7778.
    eff = rows["Effective number of positions"]
    assert (eff.before, eff.after, eff.change) == ("1.47", "2.78", "+1.31")


def test_position_rows_show_weights_with_a_bought_ticker_starting_at_zero():
    rows = {r.ticker: r for r in position_rows(_flat_view())}

    assert list(rows) == ["EVCO.DEMO", "BOND.DEMO", "IDX.DEMO"]
    assert (rows["EVCO.DEMO"].weight_before, rows["EVCO.DEMO"].weight_after) == ("80.0%", "40.0%")
    assert rows["EVCO.DEMO"].weight_change == "-40.0 pp"
    assert rows["BOND.DEMO"].weight_change == "0.0 pp"  # never "-0.0 pp"
    assert (rows["IDX.DEMO"].weight_before, rows["IDX.DEMO"].weight_after) == ("0.0%", "40.0%")
    assert rows["IDX.DEMO"].weight_change == "+40.0 pp"


def test_trade_line_states_shares_prices_and_the_valuation_session():
    view = _flat_view()
    [line] = trade_lines(view)
    session = view.reallocation.result.session.isoformat()
    assert line == (
        "Sell 100.0000 EVCO.DEMO at $40.00 = $4,000.00; buy 80.0000 IDX.DEMO at $50.00 "
        f"(raw close, {session})."
    )


def test_dollars_trade_buys_the_exact_share_count():
    trade = build_trade("EVCO.DEMO", "IDX.DEMO", "dollars", "1000")
    view = load_whatif(_flat_holdings(), "demo", _service(FlatProvider(FLAT_PRICES)), trade, 3, NOW)
    [line] = trade_lines(view)
    assert line.startswith("Sell 25.0000 EVCO.DEMO at $40.00 = $1,000.00; buy 20.0000 IDX.DEMO")


# --- one result, one context ----------------------------------------------------------------------


def test_both_sides_come_from_one_reallocation_with_one_context_and_set_of_windows():
    service = _service(SyntheticProvider())
    view = load_whatif(_demo_holdings(), "demo", service, _half_evco(), 3, NOW)
    result = view.reallocation
    realloc = result.result

    assert set(result.scenarios) == {"current", "realloc:1"}
    assert result.scenarios["current"] == result.base_portfolio_hash
    # The one context carries the dates both sides were computed on.
    assert result.context.valuation_session == realloc.session
    assert result.context.risk_window == realloc.risk_window
    assert result.context.performance_window == realloc.performance_window
    lines = window_lines(view)
    assert lines[0] == f"Valuation session {realloc.session.isoformat()} (raw close)."
    assert f"{realloc.risk_window.observations} daily returns" in lines[1]
    # Both growth paths cover the same sessions.
    assert realloc.before.performance.growth.index.equals(realloc.after.performance.growth.index)


def test_every_displayed_value_is_the_engine_value_from_the_same_reallocation():
    service = _service(SyntheticProvider())
    holdings = _demo_holdings()
    view = load_whatif(holdings, "demo", service, _half_evco(), 3, NOW)
    # An independent engine call over the same series gives the same numbers.
    tickers = [h.ticker for h in holdings] + ["IDX.DEMO"]
    direct = run_reallocation(
        holdings,
        [_half_evco()],
        service.get_series(
            list(dict.fromkeys(tickers)), LATEST.replace(year=LATEST.year - 4), LATEST
        ),
        benchmark=DEMO_BENCHMARK,
        lookback_years=3,
        now=NOW,
    ).result
    rows = _by_label(compare_rows(view))

    assert rows["Annualized volatility"].before == f"{direct.before.risk.volatility:.1%}"
    assert rows["Annualized volatility"].after == f"{direct.after.risk.volatility:.1%}"
    assert rows["Total return"].before == f"{direct.before.performance.total_return:.1%}"
    assert rows["Total return"].after == f"{direct.after.performance.total_return:.1%}"
    delta = (direct.after.risk.volatility - direct.before.risk.volatility) * 100
    assert rows["Annualized volatility"].change == f"{delta:+.1f} pp"


def test_trade_uses_the_raw_close_on_the_valuation_session_read_independently():
    service = _service(SyntheticProvider())
    view = load_whatif(_demo_holdings(), "demo", service, _half_evco(), 3, NOW)
    session = view.reallocation.result.session
    evco_close = (
        SyntheticProvider()
        .get_series("EVCO.DEMO", session, session)
        .to_frame()
        .loc[pd.Timestamp(session), "close"]
    )
    [executed] = view.reallocation.result.trades

    assert executed.sell_price == pytest.approx(evco_close, rel=1e-12)
    assert executed.shares_sold == 100  # half of the 200 held
    assert executed.proceeds == pytest.approx(100 * evco_close, rel=1e-12)


def test_the_scenario_leaves_the_saved_holdings_unchanged():
    store = SessionHoldingsStore()
    store.replace_holdings(_demo_holdings())
    before = store.list_holdings()
    snapshot = [(h.id, h.ticker, h.shares, h.updated_at) for h in before]

    load_whatif(before, "demo", _service(SyntheticProvider()), _half_evco(), 3, NOW)

    after = store.list_holdings()
    assert [(h.id, h.ticker, h.shares, h.updated_at) for h in after] == snapshot
    assert {h.ticker: h.shares for h in after}["EVCO.DEMO"] == Decimal("200")


def test_provenance_line_is_synthetic_in_demo_mode_and_dated():
    view = load_whatif(
        _demo_holdings(), "demo", _service(SyntheticProvider()), _half_evco(), 3, NOW
    )
    assert provenance_line(view, "demo") == "Data version 2026-10-20 · Synthetic demo data"


# --- errors ---------------------------------------------------------------------------------------


def test_selling_a_ticker_that_is_not_held_is_not_held():
    trade = build_trade("GOLD.DEMO", "IDX.DEMO", "fraction", "0.5")
    with pytest.raises(NotHeld) as caught:
        load_whatif(_demo_holdings(), "demo", _service(SyntheticProvider()), trade, 3, NOW)
    assert caught.value.code == "NOT_HELD"


def test_overselling_is_an_invalid_amount():
    trade = build_trade("EVCO.DEMO", "IDX.DEMO", "shares", "201")
    with pytest.raises(InvalidAmount) as caught:
        load_whatif(_demo_holdings(), "demo", _service(SyntheticProvider()), trade, 3, NOW)
    assert caught.value.code == "INVALID_AMOUNT"


def test_a_buy_ticker_with_no_recent_prices_is_data_unavailable():
    class StaleBuyPrices(FlatProvider):
        def get_series(self, ticker, start, end):
            series = super().get_series(ticker, start, end)
            if ticker == "IDX.DEMO":  # the last ten sessions are missing
                return PriceSeries(ticker, "fake", series.to_frame().iloc[:-10])
            return series

    with pytest.raises(DataUnavailable):
        load_whatif(
            _flat_holdings(), "demo", _service(StaleBuyPrices(FLAT_PRICES)), _half_evco(), 3, NOW
        )


@pytest.mark.parametrize(
    ("sell", "buy", "mode", "amount", "message"),
    [
        ("EVCO.DEMO", "IDX.DEMO", "fraction", "", "Enter an amount to sell."),
        ("EVCO.DEMO", "IDX.DEMO", "fraction", "1.5", "at most 1"),
        ("EVCO.DEMO", "IDX.DEMO", "fraction", "abc", "fraction"),
        ("EVCO.DEMO", "IDX.DEMO", "shares", "-3", "shares"),
        ("EVCO.DEMO", "EVCO.DEMO", "fraction", "0.5", "both EVCO.DEMO"),
        ("EVCO.DEMO", "not a ticker", "fraction", "0.5", "buy_ticker"),
    ],
)
def test_bad_trade_text_gives_a_readable_trade_input_error(sell, buy, mode, amount, message):
    with pytest.raises(TradeInputError, match=message):
        build_trade(sell, buy, mode, amount)


def test_the_amount_modes_map_to_trade_fields():
    assert set(AMOUNT_MODES.values()) == {"fraction", "shares", "dollars"}
    assert isinstance(build_trade("EVCO.DEMO", "IDX.DEMO", "shares", " 3 "), Trade)


# --- the tab ----------------------------------------------------------------------------------


def _demo_app(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    replace_with_sample(app.session_state["holdings_store"], "demo")
    app.run()
    assert not app.exception
    return app


def _run_scenario(app):
    [button] = [b for b in app.button if b.label == "Run scenario"]
    button.click().run()
    assert not app.exception


def _whatif_selectbox(app, label):
    [box] = [s for s in app.tabs[4].selectbox if s.label == label]
    return box


def test_demo_buy_ticker_is_a_dropdown_of_the_supported_tickers_defaulting_to_the_benchmark(
    monkeypatch,
):
    app = _demo_app(monkeypatch)
    buy = _whatif_selectbox(app, "Buy ticker")
    assert list(buy.options) == list(SUPPORTED_TICKERS)
    assert buy.value == DEMO_BENCHMARK
    assert [t.label for t in app.tabs[4].text_input] == ["Amount"]  # no free-text buy ticker


def test_demo_tab_shows_the_before_after_table_and_saved_holdings_stay_the_same(monkeypatch):
    app = _demo_app(monkeypatch)
    store = app.session_state["holdings_store"]
    snapshot = [(h.id, h.ticker, h.shares, h.updated_at) for h in store.list_holdings()]

    _run_scenario(app)

    tables = app.tabs[4].dataframe
    compare = tables[0].value
    assert list(compare.columns) == ["Metric", "Before", "After", "Change", "Computed on"]
    assert "Annualized volatility" in list(compare["Metric"])
    positions = tables[1].value.set_index("Ticker")
    assert {"EVCO.DEMO", "IDX.DEMO"} <= set(positions.index)  # the sold and the bought ticker
    assert positions.loc["IDX.DEMO", "Weight before"] != positions.loc["IDX.DEMO", "Weight after"]
    captions = " ".join(c.value for c in app.tabs[4].caption)
    assert "Hypothetical scenario" in captions
    assert "no fees, taxes or slippage" in captions
    assert "Synthetic demo data" in captions
    assert [(h.id, h.ticker, h.shares, h.updated_at) for h in store.list_holdings()] == snapshot


def test_the_tab_reports_an_oversell_without_a_table(monkeypatch):
    app = _demo_app(monkeypatch)
    [mode] = [r for r in app.tabs[4].radio if r.label == "Amount to sell"]
    mode.set_value("Number of shares")
    [amount] = app.tabs[4].text_input
    amount.set_value("201")

    _run_scenario(app)

    assert any("INVALID_AMOUNT" in e.value for e in app.tabs[4].error)
    assert not app.tabs[4].dataframe


def test_the_tab_asks_for_a_rerun_after_the_holdings_change(monkeypatch):
    app = _demo_app(monkeypatch)
    _run_scenario(app)
    assert app.tabs[4].dataframe

    store = app.session_state["holdings_store"]
    store.add_holding(Holding(ticker="GOLD.DEMO", shares="5"))
    app.run()

    assert not app.tabs[4].dataframe
    assert any("Run it again" in i.value for i in app.tabs[4].info)


LISTINGS = {
    "AAPL": ("EQUITY", "USD", "NMS"),
    "MSFT": ("EQUITY", "USD", "NMS"),
    "SPY": ("ETF", "USD", "PCX"),
    "ZZEU": ("EQUITY", "EUR", "NMS"),
}


class _Listings:
    def get_info(self, ticker):
        from copilot.market_data.provider import UnknownTicker

        if ticker not in LISTINGS:
            raise UnknownTicker(ticker)
        quote_type, currency, exchange = LISTINGS[ticker]
        info = SecurityInfo(ticker, "Synthetic Co", quote_type, currency, exchange, None)
        return VersionedInfo(info, datetime(2026, 1, 2, tzinfo=UTC))


@pytest.fixture
def local_app(monkeypatch, tmp_path):
    db_path = tmp_path / "data" / "portfolio.db"
    repository = HoldingsRepository(sqlite_engine(db_path))
    repository.replace_holdings(
        [Holding(ticker="AAPL", shares="10"), Holding(ticker="MSFT", shares="5")]
    )
    monkeypatch.setenv("APP_MODE", "local")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", db_path)
    monkeypatch.setattr(
        "validator_wiring.build_ticker_validator",
        lambda app_mode, engine_factory: LocalTickerValidator(_Listings()),
    )
    st.cache_resource.clear()
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    assert not app.exception
    yield app, db_path
    st.cache_resource.clear()


def _saved(db_path):
    return [
        (h.ticker, h.shares) for h in HoldingsRepository(sqlite_engine(db_path)).list_holdings()
    ]


def test_local_buy_ticker_is_free_text_defaulting_to_spy_and_the_default_runs(local_app):
    app, db_path = local_app
    [buy] = [t for t in app.tabs[4].text_input if t.label == "Buy ticker"]
    assert buy.value == "SPY"
    saved = _saved(db_path)

    _run_scenario(app)

    assert app.tabs[4].dataframe
    assert not app.tabs[4].error
    assert _saved(db_path) == saved


@pytest.mark.parametrize(
    ("ticker", "message"),
    [
        ("ZZEU", "listed in EUR"),
        ("NOPE", "was not found"),
    ],
)
def test_local_buy_ticker_must_pass_the_listing_validation(local_app, ticker, message):
    app, db_path = local_app
    saved = _saved(db_path)
    [buy] = [t for t in app.tabs[4].text_input if t.label == "Buy ticker"]
    buy.set_value(ticker)

    _run_scenario(app)

    assert any(message in e.value for e in app.tabs[4].error)
    assert not app.tabs[4].dataframe
    assert _saved(db_path) == saved


# --- warnings and disclosures are rendered ----------------------------------------------------


class AlternatingProvider:
    """Fully synthetic: from 50, each session moves by +amplitude then -amplitude, and so on.
    An amplitude of 0 is a flat price; a negative one moves against the positive ones."""

    def __init__(self, amplitudes):
        self.amplitudes = amplitudes

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        closes, price = [], 50.0
        for i in range(len(sessions)):
            price *= 1 + self.amplitudes[ticker] * (1 if i % 2 == 0 else -1)
            closes.append(price)
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="fake", data=frame)


def _frozen_clock_service(provider):
    return MarketDataService(provider, PriceCache(_engine()), clock=lambda: FROZEN_NOW)


def _rendered_app(monkeypatch, provider, holdings):
    """The demo app on a store of `holdings` and an offline provider, after one default scenario
    (sell half the first holding, buy IDX.DEMO)."""
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setattr(
        overview_data, "build_market_service", lambda mode, factory: _frozen_clock_service(provider)
    )
    store = SessionHoldingsStore()
    store.replace_holdings(holdings)
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.session_state["holdings_store"] = store
    app.run()
    assert not app.exception
    [selected] = [s for s in app.tabs[4].selectbox if s.label == "Sell ticker"]
    selected.set_value(holdings[0].ticker)
    _run_scenario(app)
    return app


def _captions(app):
    return [c.value for c in app.tabs[4].caption]


def _warnings(app):
    return [w.value for w in app.tabs[4].warning]


def test_zero_variance_risk_contributions_are_explained_with_before_after_scope(monkeypatch):
    app = _rendered_app(monkeypatch, FlatProvider(FLAT_PRICES), _flat_holdings())

    positions = app.tabs[4].dataframe[1].value
    assert set(positions["Risk contribution before"]) == {"n/a"}
    assert set(positions["Risk contribution after"]) == {"n/a"}
    zero_variance = [w for w in _warnings(app) if "ZERO_VARIANCE" in w]
    assert zero_variance, _warnings(app)
    assert all(w.startswith(("Before", "After")) for w in zero_variance)
    assert any("Before and after: ZERO_VARIANCE" in w for w in zero_variance)


def test_a_warning_on_one_side_only_is_scoped_to_that_side():
    holdings = [Holding(ticker="BOND.DEMO", shares="10")]
    provider = AlternatingProvider({"BOND.DEMO": 0.0, "IDX.DEMO": 0.01})
    trade = build_trade("BOND.DEMO", "IDX.DEMO", "fraction", "0.5")
    view = load_whatif(holdings, "demo", _frozen_clock_service(provider), trade, 3, NOW)

    scoped = {scope for scope, w in scenario_warnings(view) if w.code == "ZERO_VARIANCE"}
    assert scoped == {"Before"}  # a flat single holding; the mixed portfolio moves


def test_negative_risk_contribution_is_explained_when_either_side_has_one(monkeypatch):
    holdings = [
        Holding(ticker="EVCO.DEMO", shares="180"),
        Holding(ticker="BOND.DEMO", shares="20"),
    ]
    provider = AlternatingProvider({"EVCO.DEMO": 0.02, "BOND.DEMO": -0.01, "IDX.DEMO": 0.005})
    app = _rendered_app(monkeypatch, provider, holdings)

    positions = app.tabs[4].dataframe[1].value.set_index("Ticker")
    assert positions.loc["BOND.DEMO", "Risk contribution before"].startswith("-")
    assert NEGATIVE_RC_NOTE in _captions(app)


def test_negative_risk_contribution_note_is_absent_when_none_is_negative(monkeypatch):
    holdings = [
        Holding(ticker="EVCO.DEMO", shares="180"),
        Holding(ticker="BOND.DEMO", shares="20"),
    ]
    provider = AlternatingProvider({"EVCO.DEMO": 0.02, "BOND.DEMO": 0.01, "IDX.DEMO": 0.005})
    app = _rendered_app(monkeypatch, provider, holdings)

    positions = app.tabs[4].dataframe[1].value
    assert not positions["Risk contribution before"].str.startswith("-").any()
    assert not positions["Risk contribution after"].str.startswith("-").any()
    assert NEGATIVE_RC_NOTE not in _captions(app)


def test_has_negative_risk_contribution_reads_either_side():
    holdings = [Holding(ticker="EVCO.DEMO", shares="180"), Holding(ticker="BOND.DEMO", shares="20")]
    hedged = AlternatingProvider({"EVCO.DEMO": 0.02, "BOND.DEMO": -0.01, "IDX.DEMO": 0.005})
    plain = AlternatingProvider({"EVCO.DEMO": 0.02, "BOND.DEMO": 0.01, "IDX.DEMO": 0.005})
    trade = build_trade("EVCO.DEMO", "IDX.DEMO", "fraction", "0.5")

    assert has_negative_risk_contribution(
        load_whatif(holdings, "demo", _frozen_clock_service(hedged), trade, 3, NOW)
    )
    assert not has_negative_risk_contribution(
        load_whatif(holdings, "demo", _frozen_clock_service(plain), trade, 3, NOW)
    )


def test_the_tab_discloses_concentration_limits_and_no_slippage(monkeypatch):
    holdings = [Holding(ticker="EVCO.DEMO", shares="180"), Holding(ticker="BOND.DEMO", shares="20")]
    provider = AlternatingProvider({"EVCO.DEMO": 0.02, "BOND.DEMO": 0.01, "IDX.DEMO": 0.005})
    app = _rendered_app(monkeypatch, provider, holdings)
    captions = _captions(app)
    text = " ".join(captions)

    assert CONCENTRATION_NOTE in captions
    assert "ETF overlap and sector exposure are not included" in text
    assert "fees, taxes or slippage" in text  # this tab's note and the engine's assumption
    assert "No fees, taxes or slippage are included." in captions


def test_changing_the_lookback_hides_the_old_result_until_the_scenario_is_run_again(monkeypatch):
    app = _demo_app(monkeypatch)
    _run_scenario(app)
    assert app.tabs[4].dataframe
    assert "Lookback 3y." in _captions(app)

    [lookback] = [r for r in app.tabs[4].radio if r.label == "Lookback"]
    lookback.set_value("1y").run()

    assert not app.exception
    assert not app.tabs[4].dataframe
    assert "Lookback 3y." not in _captions(app)
    assert any(i.value == "Lookback changed. Run the scenario again." for i in app.tabs[4].info)

    _run_scenario(app)

    assert app.tabs[4].dataframe
    assert "Lookback 1y." in _captions(app)
    assert not any("Lookback changed" in i.value for i in app.tabs[4].info)
