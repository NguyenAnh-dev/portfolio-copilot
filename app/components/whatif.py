"""What-if tab: one-trade form and the app-rendered before/after table. UI only; no AI.

A scenario is computed on an in-memory copy of the saved holdings and is never saved.
"""

from datetime import UTC, datetime

import pandas as pd
import streamlit as st

from copilot.db.protocol import HoldingsStorage
from copilot.engine.alignment import EngineError
from copilot.engine.context import base_portfolio_hash
from copilot.market_data.provider import MarketDataError
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SUPPORTED_TICKERS, UnsupportedTickerError
from copilot.validation import TickerValidator
from overview_data import benchmark_for_mode
from risk_data import CONCENTRATION_NOTE, DEFAULT_LOOKBACK, LOOKBACKS, NEGATIVE_RC_NOTE
from whatif_data import (
    AMOUNT_MODES,
    DELTA_NOTE,
    HYPOTHETICAL_NOTE,
    TradeInputError,
    WhatIfView,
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

_RESULT_KEY = "whatif_view"

_COMPARE_COLUMNS = ["Metric", "Before", "After", "Change", "Computed on"]
_POSITION_COLUMNS = [
    "Ticker",
    "Weight before",
    "Weight after",
    "Weight change",
    "Risk contribution before",
    "Risk contribution after",
    "Risk contribution change",
]


def _buy_ticker_input(app_mode: str) -> str:
    """Demo mode picks from the supported list; local mode types a ticker that is validated on
    submit. Both default to the benchmark."""
    benchmark = benchmark_for_mode(app_mode)
    if app_mode == "demo":
        return st.selectbox(
            "Buy ticker", SUPPORTED_TICKERS, index=SUPPORTED_TICKERS.index(benchmark)
        )
    return st.text_input("Buy ticker", value=benchmark)


def _run(
    holdings,
    app_mode: str,
    service: MarketDataService,
    validator: TickerValidator,
    sell_ticker: str,
    buy_ticker: str,
    mode: str,
    amount: str,
    lookback_years: int,
) -> WhatIfView | None:
    """The view for a valid, eligible trade, or None after showing why it cannot be run."""
    try:
        trade = build_trade(sell_ticker, buy_ticker, mode, amount)
        rejection = validator.check(trade.buy_ticker)
        if rejection is not None:
            st.error(rejection)
            return None
        return load_whatif(holdings, app_mode, service, trade, lookback_years, datetime.now(UTC))
    except TradeInputError as exc:
        st.error(str(exc))
    except EngineError as exc:  # NOT_HELD, INVALID_AMOUNT, DATA_UNAVAILABLE, INSUFFICIENT_HISTORY
        st.error(f"{exc.code}: {exc}")
    except UnsupportedTickerError as exc:
        st.error(str(exc))
    except MarketDataError as exc:
        st.error(f"Market data could not be loaded: {exc}")
    except ValueError as exc:
        st.error(f"The scenario could not be analyzed: {exc}")
    return None


def _render_view(view: WhatIfView, app_mode: str) -> None:
    result = view.reallocation
    st.caption(HYPOTHETICAL_NOTE)
    st.caption(f"Lookback {view.lookback_years}y.")
    for line in window_lines(view):
        st.caption(line)
    for assumption in result.context.assumptions:
        st.caption(assumption)
    st.caption(provenance_line(view, app_mode))
    for scope, warning in scenario_warnings(view):
        prefix = "" if scope is None else f"{scope}: "
        st.warning(f"{prefix}{warning.code}: {warning.message}")

    st.subheader("Trade")
    for line in trade_lines(view):
        st.write(line)

    st.subheader("Before and after")
    rows = compare_rows(view)
    st.dataframe(
        pd.DataFrame(
            [[r.label, r.before, r.after, r.change, r.basis] for r in rows],
            columns=_COMPARE_COLUMNS,
        ),
        hide_index=True,
        width="stretch",
    )
    st.subheader("Positions")
    positions = position_rows(view)
    st.dataframe(
        pd.DataFrame(
            [
                [
                    r.ticker,
                    r.weight_before,
                    r.weight_after,
                    r.weight_change,
                    r.rc_before,
                    r.rc_after,
                    r.rc_change,
                ]
                for r in positions
            ],
            columns=_POSITION_COLUMNS,
        ),
        hide_index=True,
        width="stretch",
    )
    st.caption(DELTA_NOTE)
    if has_negative_risk_contribution(view):
        st.caption(NEGATIVE_RC_NOTE)
    st.caption(CONCENTRATION_NOTE)
    st.caption(
        f"Scenario current {result.scenarios['current'][:12]} · "
        + " · ".join(f"{k} {v[:12]}" for k, v in result.scenarios.items() if k != "current")
        + f" · context {result.context.context_id}."
    )


def render_whatif(
    storage: HoldingsStorage,
    app_mode: str,
    service: MarketDataService,
    validator: TickerValidator,
) -> None:
    holdings = storage.list_holdings()
    if not holdings:
        st.info("Add holdings in the Holdings tab to try a what-if.")
        return

    st.write("Sell part of one holding and buy another. Nothing here is saved.")
    choice = st.radio(
        "Lookback",
        list(LOOKBACKS),
        index=list(LOOKBACKS).index(DEFAULT_LOOKBACK),
        horizontal=True,
        key="whatif_lookback",
    )
    with st.form("whatif_trade"):
        sell_ticker = st.selectbox("Sell ticker", [h.ticker for h in holdings])
        mode_label = st.radio("Amount to sell", list(AMOUNT_MODES), horizontal=True)
        amount = st.text_input(
            "Amount",
            value="0.5",
            help="A fraction between 0 and 1, a number of shares, or dollars of proceeds.",
        )
        buy_ticker = _buy_ticker_input(app_mode)
        submitted = st.form_submit_button("Run scenario")

    if submitted:
        st.session_state[_RESULT_KEY] = _run(
            holdings,
            app_mode,
            service,
            validator,
            sell_ticker,
            buy_ticker,
            AMOUNT_MODES[mode_label],
            amount,
            LOOKBACKS[choice],
        )

    view = st.session_state.get(_RESULT_KEY)
    if view is None:
        return
    if view.reallocation.base_portfolio_hash != base_portfolio_hash(holdings):
        st.info("Your holdings changed since this scenario was run. Run it again.")
        return
    if view.lookback_years != LOOKBACKS[choice]:
        st.info("Lookback changed. Run the scenario again.")
        return
    _render_view(view, app_mode)
