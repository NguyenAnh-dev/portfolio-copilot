"""Formats the coverage panel from the engine's structured results. UI-independent: no Streamlit
import.

Windows, counts, per-ticker coverage and the data version are read from the `RiskView`'s context and
`TickerCoverage` records. Warning messages are shown as the engine wrote them; nothing is parsed
out of them.
"""

from dataclasses import dataclass

from copilot.engine.alignment import (
    PERFORMANCE_SUBWINDOW,
    PERFORMANCE_UNAVAILABLE,
    WINDOW_SHORTENED,
    EngineWarning,
)
from overview_data import source_label
from risk_data import NOT_AVAILABLE, RiskView, all_warnings, data_dates

# These explain why a window starts where it does or is missing; they are shown beside the windows.
WINDOW_WARNING_CODES = frozenset({WINDOW_SHORTENED, PERFORMANCE_SUBWINDOW, PERFORMANCE_UNAVAILABLE})

PERFORMANCE_UNAVAILABLE_TEXT = "Unavailable (see the window notes)."


@dataclass(frozen=True)
class WindowSummary:
    title: str
    dates: str  # "<start> to <end>" or the unavailable text
    count: str  # observations or sessions, with the unit; the unavailable text when absent
    basis: str  # which results use this window


@dataclass(frozen=True)
class TickerCoverageRow:
    ticker: str
    role: str  # "Holding" or "Benchmark"
    candidate_returns: int
    valid_returns: int
    dropped_returns: int
    dropped_share: str  # dropped / candidate, one decimal, display only
    over_threshold: bool  # strictly more than 2% dropped, the engine's data-quality rule


@dataclass(frozen=True)
class DataVersionRow:
    ticker: str
    source: str
    fetch_id: str
    fetched_at: str  # UTC


def risk_window_summary(view: RiskView) -> WindowSummary:
    window = view.analysis.context.risk_window
    basis = "Volatility, risk contribution, beta, correlation"
    if window is None:
        return WindowSummary("Risk window", NOT_AVAILABLE, NOT_AVAILABLE, basis)
    return WindowSummary(
        "Risk window",
        f"{window.start.isoformat()} to {window.end.isoformat()}",
        f"{window.observations} daily return observations",
        basis,
    )


def performance_window_summary(view: RiskView) -> WindowSummary:
    window = view.analysis.context.performance_window
    basis = "Total and annualized return, max drawdown, growth chart"
    if window is None:
        return WindowSummary(
            "Performance window", PERFORMANCE_UNAVAILABLE_TEXT, PERFORMANCE_UNAVAILABLE_TEXT, basis
        )
    return WindowSummary(
        "Performance window",
        f"{window.start.isoformat()} to {window.end.isoformat()}",
        f"{window.sessions} price sessions (the first is the base price)",
        basis,
    )


def ticker_coverage_rows(view: RiskView) -> list[TickerCoverageRow]:
    """One row per involved ticker, benchmark included, from the engine's coverage report."""
    benchmark = view.analysis.context.benchmark
    return [
        TickerCoverageRow(
            ticker=c.ticker,
            role="Benchmark" if c.ticker == benchmark else "Holding",
            candidate_returns=c.candidate_returns,
            valid_returns=c.valid_returns,
            dropped_returns=c.missing_returns,
            dropped_share=f"{c.missing_returns / c.candidate_returns:.1%}"
            if c.candidate_returns
            else NOT_AVAILABLE,
            over_threshold=c.missing_returns * 50 > c.candidate_returns,
        )
        for c in view.analysis.result.coverage
    ]


def window_warnings(view: RiskView) -> list[EngineWarning]:
    return [w for w in all_warnings(view) if w.code in WINDOW_WARNING_CODES]


def other_warnings(view: RiskView) -> list[EngineWarning]:
    return [w for w in all_warnings(view) if w.code not in WINDOW_WARNING_CODES]


def data_version_rows(view: RiskView) -> list[DataVersionRow]:
    return [
        DataVersionRow(
            d.ticker,
            d.source,
            d.fetch_id,
            d.fetched_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
        )
        for d in view.analysis.context.data_version
    ]


def lookback_label(choice: str) -> str:
    return f"Coverage for the {choice} lookback."


def context_lines(view: RiskView, app_mode: str) -> list[str]:
    context = view.analysis.context
    return [
        f"Valuation session {context.valuation_session.isoformat()} · benchmark "
        f"{context.benchmark} · data version {data_dates(view)} · {source_label(app_mode)}",
        f"Context {context.context_id}.",
    ]
