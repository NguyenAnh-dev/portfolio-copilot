"""Coverage tab: the lookback's risk and performance windows, observations, dropped observations per
ticker, warnings and data version. UI only."""

from datetime import UTC, datetime

import pandas as pd
import streamlit as st

from copilot.db.protocol import HoldingsStorage
from copilot.engine.alignment import DataUnavailable, EngineError
from copilot.market_data.provider import MarketDataError
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import UnsupportedTickerError
from coverage_data import (
    WindowSummary,
    context_lines,
    data_version_rows,
    lookback_label,
    other_warnings,
    performance_window_summary,
    risk_window_summary,
    ticker_coverage_rows,
    window_warnings,
)
from risk_data import DEFAULT_LOOKBACK, LOOKBACKS, load_risk

THRESHOLD_NOTE = (
    "Dropped returns are candidate returns a ticker has no valid return for. A return is dropped "
    "when either price is missing; a gap is never filled. More than 2% dropped for a ticker "
    "raises a data-quality warning."
)


def _render_window(summary: WindowSummary) -> None:
    st.markdown(f"**{summary.title}**")
    st.write(summary.dates)
    st.caption(summary.count)
    st.caption(f"Used for: {summary.basis}.")


def render_coverage(storage: HoldingsStorage, app_mode: str, service: MarketDataService) -> None:
    holdings = storage.list_holdings()
    if not holdings:
        st.info("Add holdings in the Holdings tab to see data coverage.")
        return

    choice = st.radio(
        "Lookback",
        list(LOOKBACKS),
        index=list(LOOKBACKS).index(DEFAULT_LOOKBACK),
        horizontal=True,
        key="coverage_lookback",
    )
    try:
        view = load_risk(holdings, app_mode, service, LOOKBACKS[choice], datetime.now(UTC))
    except EngineError as exc:  # DATA_UNAVAILABLE, INSUFFICIENT_HISTORY
        label = "DATA_UNAVAILABLE" if isinstance(exc, DataUnavailable) else exc.code
        st.error(f"{label}: {exc}")
        return
    except UnsupportedTickerError as exc:
        st.error(str(exc))
        return
    except MarketDataError as exc:
        st.error(f"Market data could not be loaded: {exc}")
        return
    except ValueError as exc:
        st.error(f"The portfolio could not be analyzed: {exc}")
        return

    st.caption(lookback_label(choice))
    for line in context_lines(view, app_mode):
        st.caption(line)

    st.subheader("Analysis windows")
    risk_column, performance_column = st.columns(2)
    with risk_column:
        _render_window(risk_window_summary(view))
    with performance_column:
        _render_window(performance_window_summary(view))
    notes = window_warnings(view)
    if notes:
        st.markdown("**Window notes**")
        for warning in notes:
            st.warning(f"{warning.code}: {warning.message}")
    else:
        st.caption("Both windows cover the full lookback; no window was shortened.")

    st.subheader("Observations by ticker")
    rows = ticker_coverage_rows(view)
    st.dataframe(
        pd.DataFrame(
            {
                "Ticker": [r.ticker for r in rows],
                "Role": [r.role for r in rows],
                "Candidate returns": [r.candidate_returns for r in rows],
                "Valid returns": [r.valid_returns for r in rows],
                "Dropped returns": [r.dropped_returns for r in rows],
                "Dropped share": [r.dropped_share for r in rows],
                "Over 2%": ["Yes" if r.over_threshold else "No" for r in rows],
            }
        ),
        hide_index=True,
        width="stretch",
    )
    st.caption(THRESHOLD_NOTE)

    st.subheader("Other warnings")
    others = other_warnings(view)
    if not others:
        st.caption("No other warnings.")
    for warning in others:
        st.warning(f"{warning.code}: {warning.message}")

    st.subheader("Data version")
    versions = data_version_rows(view)
    st.dataframe(
        pd.DataFrame(
            {
                "Ticker": [v.ticker for v in versions],
                "Source": [v.source for v in versions],
                "Fetch": [v.fetch_id for v in versions],
                "Fetched at": [v.fetched_at for v in versions],
            }
        ),
        hide_index=True,
        width="stretch",
    )
