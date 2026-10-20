"""Loads and formats the Risk tab's results from the engine. UI-independent: no Streamlit import.

Every number comes from `run_analysis` and `run_comparison`; this module fetches prices, calls them
with the same series and `now`, and turns their results into display strings and chart series.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from copilot.domain import Holding
from copilot.engine.alignment import EngineWarning
from copilot.engine.analysis import Analysis, run_analysis, run_comparison
from copilot.engine.benchmark import Comparison
from copilot.engine.context import EngineResult
from copilot.market_data.calendar import latest_completed_session
from copilot.market_data.service import MarketDataService
from overview_data import benchmark_for_mode, source_label

LOOKBACKS = {"1y": 1, "3y": 3, "5y": 5}
DEFAULT_LOOKBACK = "3y"

# The first return in a window needs the session before it, and the valuation session can be a few
# sessions older than the latest one, so the fetch starts this many days before the nominal start.
_FETCH_MARGIN_DAYS = 14

NOT_AVAILABLE = "n/a"

HYPOTHETICAL_LABEL = (
    "Hypothetical: today's weights, held constant and rebalanced daily, "
    "applied to {start} to {end}."
)
ASSUMPTIONS_NOTE = (
    "All historical results are hypothetical. They assume today's weights held constant and "
    "rebalanced daily, with no fees or taxes. They are not your actual returns."
)
CONCENTRATION_NOTE = (
    "Position concentration describes how lopsided the weights are across positions only. "
    "ETF overlap and sector exposure are not included, so several overlapping funds can look "
    "diversified by position count. This is not a diversification score."
)
NEGATIVE_RC_NOTE = (
    "A negative risk contribution is an offsetting contribution: that position moved against "
    "the rest of the portfolio on balance, so it reduced total variance."
)


@dataclass(frozen=True, eq=False)
class RiskView:
    """Both engine results for one lookback, built from the same series, `now` and holdings."""

    lookback_years: int
    analysis: EngineResult[Analysis]
    comparison: EngineResult[Comparison]


@dataclass(frozen=True)
class MetricRow:
    label: str
    portfolio: str
    benchmark: str | None  # None where the metric is defined against the benchmark itself
    basis: str  # which window the metric is computed on


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # Feb 29 in a year that has none
        return day.replace(year=day.year - years, day=28)


def load_risk(
    holdings: Sequence[Holding],
    app_mode: str,
    service: MarketDataService,
    lookback_years: int,
    now: datetime,
) -> RiskView:
    """Fetch the lookback's prices for every holding and the benchmark, then run the engine.

    The fetch range only limits what is downloaded. The valuation session and both windows are
    chosen by the engine, which also reports every shortening as a warning.
    """
    benchmark = benchmark_for_mode(app_mode)
    latest = latest_completed_session(now)
    start = _years_before(latest, lookback_years) - timedelta(days=_FETCH_MARGIN_DAYS)
    tickers = list(dict.fromkeys([h.ticker for h in holdings] + [benchmark]))
    series = service.get_series(tickers, start, latest)
    return RiskView(
        lookback_years,
        run_analysis(holdings, series, benchmark=benchmark, lookback_years=lookback_years, now=now),
        run_comparison(
            holdings, series, benchmark=benchmark, lookback_years=lookback_years, now=now
        ),
    )


def pct(value: float | None) -> str:
    """One decimal place for display only; the engine's value is never rounded."""
    return NOT_AVAILABLE if value is None else f"{value:.1%}"


def number(value: float | None) -> str:
    return NOT_AVAILABLE if value is None else f"{value:.2f}"


def data_dates(view: RiskView) -> str:
    """The UTC date(s) the analyzed prices were fetched, as one date or a range."""
    fetched = sorted(
        {d.fetched_at.astimezone(UTC).date() for d in view.analysis.context.data_version}
    )
    if len(fetched) == 1:
        return fetched[0].isoformat()
    return f"{fetched[0].isoformat()} to {fetched[-1].isoformat()}"


def provenance_line(view: RiskView, app_mode: str) -> str:
    """Source (labelled synthetic in demo mode) and data-version fetch date(s)."""
    return f"Data version {data_dates(view)} · {source_label(app_mode)}"


def hypothetical_label(view: RiskView) -> str | None:
    """The mandatory backtest label with the performance window's actual dates, or None."""
    window = view.analysis.context.performance_window
    if window is None:
        return None
    return HYPOTHETICAL_LABEL.format(start=window.start.isoformat(), end=window.end.isoformat())


def window_lines(view: RiskView) -> list[str]:
    """The actual analysis dates, for the caption under the controls."""
    context = view.analysis.context
    risk_window = context.risk_window
    performance = context.performance_window
    lines = [f"Valuation session {context.valuation_session.isoformat()} (raw close)."]
    lines.append(
        NOT_AVAILABLE
        if risk_window is None
        else f"Risk window (volatility, risk contribution, beta, correlation): "
        f"{risk_window.start.isoformat()} to {risk_window.end.isoformat()}, "
        f"{risk_window.observations} daily returns."
    )
    lines.append(
        "Performance window (return, drawdown): unavailable."
        if performance is None
        else f"Performance window (return, drawdown): {performance.start.isoformat()} to "
        f"{performance.end.isoformat()}, {performance.sessions} price sessions."
    )
    return lines


def metric_rows(view: RiskView) -> list[MetricRow]:
    """Portfolio and benchmark side by side in the same units, from the one comparison."""
    comparison = view.comparison.result
    portfolio, benchmark = comparison.portfolio_performance, comparison.benchmark_performance

    def perf(field: str):
        return (
            pct(None if portfolio is None else getattr(portfolio, field)),
            pct(None if benchmark is None else getattr(benchmark, field)),
        )

    total, annualized, drawdown = (
        perf("total_return"),
        perf("annualized_return"),
        perf("max_drawdown"),
    )
    risk_basis, perf_basis = "risk window", "performance window"
    return [
        MetricRow(
            "Annualized volatility",
            pct(comparison.portfolio_volatility),
            pct(comparison.benchmark_volatility),
            risk_basis,
        ),
        MetricRow("Total return", *total, perf_basis),
        MetricRow("Annualized return", *annualized, perf_basis),
        MetricRow("Max drawdown", *drawdown, perf_basis),
        MetricRow("Beta vs benchmark", number(comparison.beta), None, risk_basis),
        MetricRow("Correlation", number(comparison.correlation), None, risk_basis),
    ]


def concentration_rows(view: RiskView) -> list[tuple[str, str]]:
    value = view.analysis.result.concentration
    return [
        ("Largest position", pct(value.largest_weight)),
        ("Top-3 positions", pct(value.top3_weight)),
        ("HHI (position concentration)", f"{value.hhi:.4f}"),
        ("Effective number of positions", f"{value.effective_positions:.2f}"),
    ]


def risk_contribution_frame(view: RiskView) -> pd.DataFrame | None:
    """Weight and risk contribution per holding as fractions, or None when contributions are
    undefined (zero portfolio variance)."""
    result = view.analysis.result
    contributions = result.risk.risk_contributions
    if contributions is None:
        return None
    positions = result.valuation.positions
    return pd.DataFrame(
        {
            "Ticker": [p.ticker for p in positions],
            "Weight": [p.weight for p in positions],
            "Risk contribution": [contributions[p.ticker] for p in positions],
        }
    )


def growth_percent_frame(view: RiskView) -> pd.DataFrame | None:
    """Cumulative return in percent, both series starting at 0% on the same sessions, or None
    when performance is unavailable."""
    comparison = view.comparison.result
    portfolio, benchmark = comparison.portfolio_performance, comparison.benchmark_performance
    if portfolio is None or benchmark is None:
        return None
    return pd.DataFrame(
        {
            "Portfolio": (portfolio.growth - 1.0) * 100.0,
            comparison.benchmark: (benchmark.growth.reindex(portfolio.growth.index) - 1.0) * 100.0,
        }
    )


def drawdown_percent_series(view: RiskView) -> pd.Series | None:
    """Portfolio drawdown from its running peak, in percent, over the continuous growth path."""
    performance = view.comparison.result.portfolio_performance
    if performance is None:
        return None
    growth = performance.growth
    return (growth / growth.cummax() - 1.0) * 100.0


def all_warnings(view: RiskView) -> list[EngineWarning]:
    """Context warnings, then metric-level ones, each distinct (code, message) once."""
    merged = (
        list(view.analysis.warnings)
        + list(view.analysis.result.risk.warnings)
        + list(view.comparison.warnings)
        + list(view.comparison.result.warnings)
    )
    seen: set[tuple[str, str]] = set()
    unique: list[EngineWarning] = []
    for warning in merged:
        if (warning.code, warning.message) not in seen:
            seen.add((warning.code, warning.message))
            unique.append(warning)
    return unique
