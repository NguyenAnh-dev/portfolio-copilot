"""Risk tab: lookback, metric cards, cumulative return versus benchmark, drawdown, risk
contribution versus weight, and position-concentration disclosures. UI only."""

from datetime import UTC, datetime

import plotly.graph_objects as go
import streamlit as st

from copilot.db.protocol import HoldingsStorage
from copilot.engine.alignment import DataUnavailable, EngineError
from copilot.market_data.provider import MarketDataError
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import UnsupportedTickerError
from risk_data import (
    ASSUMPTIONS_NOTE,
    CONCENTRATION_NOTE,
    DEFAULT_LOOKBACK,
    LOOKBACKS,
    NEGATIVE_RC_NOTE,
    RiskView,
    all_warnings,
    concentration_rows,
    drawdown_percent_series,
    growth_percent_frame,
    hypothetical_label,
    load_risk,
    metric_rows,
    provenance_line,
    risk_contribution_frame,
    window_lines,
)

_MARGIN = {"t": 10, "b": 10, "l": 10, "r": 10}


def _growth_chart(view: RiskView) -> go.Figure | None:
    frame = growth_percent_frame(view)
    if frame is None:
        return None
    figure = go.Figure()
    for name in frame.columns:
        figure.add_scatter(x=frame.index, y=frame[name], mode="lines", name=name)
    figure.update_layout(
        margin=_MARGIN, height=340, yaxis_title="Cumulative return (%)", hovermode="x unified"
    )
    return figure


def _drawdown_chart(view: RiskView) -> go.Figure | None:
    series = drawdown_percent_series(view)
    if series is None:
        return None
    figure = go.Figure(go.Scatter(x=series.index, y=series, fill="tozeroy", name="Drawdown"))
    figure.update_layout(margin=_MARGIN, height=280, yaxis_title="Drawdown (%)")
    return figure


def _contribution_chart(view: RiskView) -> go.Figure | None:
    frame = risk_contribution_frame(view)
    if frame is None:
        return None
    figure = go.Figure()
    figure.add_bar(x=frame["Ticker"], y=frame["Weight"] * 100, name="Weight")
    figure.add_bar(x=frame["Ticker"], y=frame["Risk contribution"] * 100, name="Risk contribution")
    figure.update_layout(margin=_MARGIN, height=320, barmode="group", yaxis_title="Share (%)")
    return figure


def _render_metrics(view: RiskView) -> None:
    benchmark = view.comparison.result.benchmark
    rows = metric_rows(view)
    for start in range(0, len(rows), 3):
        for column, row in zip(st.columns(3), rows[start : start + 3], strict=False):
            with column:
                st.metric(row.label, row.portfolio, help=f"Computed on the {row.basis}.")
                if row.benchmark is not None:
                    st.caption(f"Benchmark {benchmark}: {row.benchmark}")


def render_risk(storage: HoldingsStorage, app_mode: str, service: MarketDataService) -> None:
    holdings = storage.list_holdings()
    if not holdings:
        st.info("Add holdings in the Holdings tab to see the risk analysis.")
        return

    choice = st.radio(
        "Lookback",
        list(LOOKBACKS),
        index=list(LOOKBACKS).index(DEFAULT_LOOKBACK),
        horizontal=True,
        key="risk_lookback",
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

    st.caption(ASSUMPTIONS_NOTE)
    for line in window_lines(view):
        st.caption(line)
    st.caption(provenance_line(view, app_mode))
    for warning in all_warnings(view):
        st.warning(f"{warning.code}: {warning.message}")

    st.subheader("Hypothetical risk and return")
    _render_metrics(view)

    label = hypothetical_label(view)
    st.subheader("Cumulative return versus benchmark")
    growth = _growth_chart(view)
    if growth is None:
        st.info(
            "Return, drawdown and the cumulative chart are unavailable: the holdings and the "
            "benchmark have no continuous run of enough common price sessions in this lookback "
            "(see the warnings above). Risk measures below use the risk window."
        )
    else:
        st.caption(label)
        st.plotly_chart(growth, width="stretch")
        st.subheader("Drawdown")
        st.caption(label)
        st.plotly_chart(_drawdown_chart(view), width="stretch")

    st.subheader("Risk contribution versus weight")
    contribution = _contribution_chart(view)
    if contribution is None:
        st.info("Risk contributions are undefined because the portfolio had zero variance.")
    else:
        st.plotly_chart(contribution, width="stretch")
        frame = risk_contribution_frame(view)
        if (frame["Risk contribution"] < 0).any():
            st.caption(NEGATIVE_RC_NOTE)

    st.subheader("Position concentration")
    for column, (name, value) in zip(st.columns(4), concentration_rows(view), strict=True):
        column.metric(name, value)
    st.caption(CONCENTRATION_NOTE)
    st.caption(f"Context {view.analysis.context.context_id}.")
