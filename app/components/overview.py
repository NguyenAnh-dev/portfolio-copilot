"""Overview tab: total value, valuation session, allocation chart and table. UI only."""

from datetime import UTC, datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from copilot.db.protocol import HoldingsStorage
from copilot.engine.alignment import DataUnavailable
from copilot.market_data.provider import MarketDataError
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import UnsupportedTickerError
from overview_data import load_valuation, source_label


def _data_dates(result) -> str:
    fetched = sorted({d.fetched_at.astimezone(UTC).date() for d in result.context.data_version})
    if len(fetched) == 1:
        return fetched[0].isoformat()
    return f"{fetched[0].isoformat()} to {fetched[-1].isoformat()}"


def _table(valuation) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Ticker": [p.ticker for p in valuation.positions],
            "Shares": [str(p.shares) for p in valuation.positions],
            "Close": [f"{p.price:,.2f}" for p in valuation.positions],
            "Value": [f"{p.value:,.2f}" for p in valuation.positions],
            "Weight": [f"{p.weight:.1%}" for p in valuation.positions],
        }
    )


def _allocation_chart(valuation) -> go.Figure:
    figure = go.Figure(
        go.Pie(
            labels=[p.ticker for p in valuation.positions],
            values=[p.value for p in valuation.positions],
            hole=0.45,
            sort=False,
        )
    )
    figure.update_layout(margin={"t": 10, "b": 10, "l": 10, "r": 10}, height=340)
    return figure


def render_overview(storage: HoldingsStorage, app_mode: str, service: MarketDataService) -> None:
    holdings = storage.list_holdings()
    if not holdings:
        st.info("Add holdings in the Holdings tab to see the overview.")
        return
    try:
        result = load_valuation(holdings, app_mode, service, datetime.now(UTC))
    except DataUnavailable as exc:
        st.error(f"DATA_UNAVAILABLE: {exc}")
        return
    except UnsupportedTickerError as exc:
        st.error(str(exc))
        return
    except MarketDataError as exc:
        st.error(f"Market data could not be loaded: {exc}")
        return
    except ValueError as exc:  # e.g. a share count whose value is not a finite float64
        st.error(f"The portfolio could not be valued: {exc}")
        return

    valuation = result.result
    st.metric("Total value (USD)", f"{valuation.total_value:,.2f}")
    st.caption(
        f"Valuation session {valuation.session.isoformat()} (raw close) · "
        f"Data version {_data_dates(result)} · {source_label(app_mode)}"
    )
    for warning in result.warnings:
        st.warning(f"{warning.code}: {warning.message}")

    st.plotly_chart(_allocation_chart(valuation), width="stretch")
    st.dataframe(_table(valuation), hide_index=True, width="stretch")
    st.caption(
        f"Benchmark {result.context.benchmark} is fetched only to choose the valuation session. "
        f"Context {result.context.context_id}."
    )
