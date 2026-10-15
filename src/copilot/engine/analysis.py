"""Engine entry points: valuation, analysis, benchmark comparison and reallocation, each returning
its result with the base and scenario hashes, an `AnalysisContext` and warnings (PLAN section 5,
"Application interfaces"; section 6, data rules 3-5).

These assemble the approved functions of `copilot.engine` and add no formula of their own.

Involved tickers are the holdings (in holding order), then the reallocation buy tickers (in trade
order), then the benchmark, each listed once. Every involved ticker needs a series in `series`, a
mapping ticker -> `VersionedSeries` as `MarketDataService.get_series` returns it; a missing one
raises `DataUnavailable` naming it, and series for other tickers are ignored. The valuation session
is chosen over all involved tickers with `valuation_session(now)`, and the risk and performance
windows over all of them too, so a benchmark gap or late start is disclosed the same way by every
entry point that has windows.

Window. `lookback_years` is 1, 3 or 5. The window ends on the valuation session and is requested
from the same calendar date `lookback_years` earlier (Feb 29 -> Feb 28); `align()` and
`performance_window()` apply their own rules from there.

Warnings, in order: the involved series' data warnings (in data-version order), the valuation
session's warning, then those of `align()` and `performance_window()`. Metric-level warnings stay
on their objects (`Risk`, `Comparison`).

`now` is required, so identical arguments give identical ids; it matters only through the
valuation session. Inputs are only read: saved holdings are never modified.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from copilot.domain import Holding, Trade
from copilot.engine.alignment import (
    DataUnavailable,
    EngineWarning,
    TickerCoverage,
    align,
    performance_window,
    valuation_session,
)
from copilot.engine.benchmark import Comparison, compare
from copilot.engine.concentration import Concentration, concentration
from copilot.engine.context import (
    AnalysisContext,
    DataVersion,
    EngineResult,
    base_portfolio_hash,
    build_context,
    data_version_entry,
    holdings_hash,
)
from copilot.engine.performance import Performance, performance
from copilot.engine.reallocation import NO_COSTS, Reallocation, simulate
from copilot.engine.risk import Risk, risk
from copilot.engine.valuation import Valuation, valuation
from copilot.market_data.provider import PriceSeries

if TYPE_CHECKING:
    from copilot.market_data.service import VersionedSeries

LOOKBACK_YEARS = (1, 3, 5)
CURRENT = "current"

VALUED = "Holdings are valued at the raw close on {}."
CONSTANT_WEIGHTS = "Hypothetical: today's weights, held constant and rebalanced daily."
LEGS = "Both legs of every trade are valued at the raw close on {}."


@dataclass(frozen=True, eq=False)
class Analysis:
    """The current portfolio on the context's windows. `performance` is None when unavailable.
    `coverage` lists every involved ticker, benchmark included; the metrics use the holdings."""

    valuation: Valuation
    risk: Risk
    performance: Performance | None
    concentration: Concentration
    coverage: tuple[TickerCoverage, ...]


@dataclass(frozen=True)
class _Prepared:
    holdings: tuple[Holding, ...]
    base_hash: str
    series: tuple[PriceSeries, ...]  # involved tickers, in involved order
    data_version: tuple[DataVersion, ...]
    session: date
    warnings: tuple[EngineWarning, ...]  # data warnings, then the valuation session's


def _check_lookback(lookback_years: object) -> int:
    if type(lookback_years) is not int or lookback_years not in LOOKBACK_YEARS:
        raise ValueError(f"lookback_years must be one of {LOOKBACK_YEARS}, got {lookback_years!r}")
    return lookback_years


def _years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # Feb 29 in a year that has none
        return day.replace(year=day.year - years, day=28)


def _prepare(
    holdings: Sequence[Holding],
    series: Mapping[str, "VersionedSeries"],
    benchmark: str,
    buy_tickers: Sequence[str],
    now: datetime,
) -> _Prepared:
    holdings = tuple(holdings)
    if not holdings:
        raise ValueError("at least one holding is required")
    if not isinstance(benchmark, str) or not benchmark:
        raise ValueError("benchmark must be a non-empty ticker")
    if now is None:
        raise ValueError("now is required")

    involved: list[str] = []
    for ticker in [h.ticker for h in holdings] + list(buy_tickers) + [benchmark]:
        if ticker not in involved:
            involved.append(ticker)
    missing = [t for t in involved if t not in series]
    if missing:
        raise DataUnavailable(
            f"No price series for {', '.join(missing)}; a series is never substituted."
        )
    for ticker in involved:
        if series[ticker].series.ticker != ticker:
            raise ValueError(
                f"The series given for {ticker} is for {series[ticker].series.ticker}."
            )

    data_version = tuple(
        data_version_entry(t, series[t].fetch_id, series[t].series.source, series[t].fetched_at)
        for t in sorted(involved)
    )
    data_warnings = tuple(
        EngineWarning(w.code, w.message) for d in data_version for w in series[d.ticker].warnings
    )
    base_hash = base_portfolio_hash(holdings)
    price_series = tuple(series[t].series for t in involved)
    chosen = valuation_session(price_series, now)
    return _Prepared(
        holdings=holdings,
        base_hash=base_hash,
        series=price_series,
        data_version=data_version,
        session=chosen.session,
        warnings=data_warnings + chosen.warnings,
    )


def _context(
    prepared: _Prepared, perf_window, risk_window, benchmark: str, assumptions: Sequence[str]
) -> AnalysisContext:
    return build_context(
        prepared.data_version, prepared.session, perf_window, risk_window, benchmark, assumptions
    )


def _backtest_assumptions(session: date) -> tuple[str, ...]:
    return (VALUED.format(session.isoformat()), CONSTANT_WEIGHTS, NO_COSTS)


def run_valuation(
    holdings: Sequence[Holding],
    series: Mapping[str, "VersionedSeries"],
    *,
    benchmark: str,
    now: datetime,
) -> EngineResult[Valuation]:
    """Values and weights of the saved holdings at the valuation session."""
    prepared = _prepare(holdings, series, benchmark, (), now)
    result = valuation(prepared.holdings, prepared.series, prepared.session)
    context = _context(
        prepared, None, None, benchmark, (VALUED.format(prepared.session.isoformat()),)
    )
    return EngineResult(
        base_portfolio_hash=prepared.base_hash,
        scenarios={CURRENT: prepared.base_hash},
        context=context,
        result=result,
        warnings=prepared.warnings,
    )


def _windows(prepared: _Prepared, lookback_years: int):
    end = prepared.session
    start = _years_before(end, lookback_years)
    return align(prepared.series, start, end), performance_window(prepared.series, start, end)


def run_analysis(
    holdings: Sequence[Holding],
    series: Mapping[str, "VersionedSeries"],
    *,
    benchmark: str,
    lookback_years: int,
    now: datetime,
) -> EngineResult[Analysis]:
    """Valuation, risk, performance and concentration of the saved holdings."""
    lookback_years = _check_lookback(lookback_years)
    prepared = _prepare(holdings, series, benchmark, (), now)
    value = valuation(prepared.holdings, prepared.series, prepared.session)
    alignment, perf = _windows(prepared, lookback_years)

    weights = {p.ticker: p.weight for p in value.positions}
    held = list(weights)
    result = Analysis(
        valuation=value,
        risk=risk(weights, alignment.returns[held]),
        performance=None
        if perf.window is None
        else performance(weights, perf.window, perf.returns[held]),
        concentration=concentration(weights),
        coverage=alignment.coverage,
    )
    context = _context(
        prepared,
        perf.window,
        alignment.risk_window,
        benchmark,
        _backtest_assumptions(prepared.session),
    )
    return EngineResult(
        base_portfolio_hash=prepared.base_hash,
        scenarios={CURRENT: prepared.base_hash},
        context=context,
        result=result,
        warnings=prepared.warnings + alignment.warnings + perf.warnings,
    )


def run_comparison(
    holdings: Sequence[Holding],
    series: Mapping[str, "VersionedSeries"],
    *,
    benchmark: str,
    lookback_years: int,
    now: datetime,
) -> EngineResult[Comparison]:
    """The saved holdings against the benchmark, on the same windows as `run_analysis`."""
    lookback_years = _check_lookback(lookback_years)
    prepared = _prepare(holdings, series, benchmark, (), now)
    value = valuation(prepared.holdings, prepared.series, prepared.session)
    alignment, perf = _windows(prepared, lookback_years)

    weights = {p.ticker: p.weight for p in value.positions}
    result = compare(weights, benchmark, alignment.returns, perf)
    context = _context(
        prepared,
        perf.window,
        alignment.risk_window,
        benchmark,
        _backtest_assumptions(prepared.session),
    )
    return EngineResult(
        base_portfolio_hash=prepared.base_hash,
        scenarios={CURRENT: prepared.base_hash},
        context=context,
        result=result,
        warnings=prepared.warnings + alignment.warnings + perf.warnings,
    )


def run_reallocation(
    holdings: Sequence[Holding],
    trades: Sequence[Trade],
    series: Mapping[str, "VersionedSeries"],
    *,
    benchmark: str,
    lookback_years: int,
    now: datetime,
    scenario_number: int = 1,
) -> EngineResult[Reallocation]:
    """A hypothetical reallocation on an in-memory copy; saved holdings are never modified.

    The scenarios are "current" (the base hash) and "realloc:<scenario_number>" (the hash of the
    after positions). The engine keeps no counter; the caller numbers follow-up scenarios.
    """
    if type(scenario_number) is not int or scenario_number < 1:
        raise ValueError(f"scenario_number must be an int >= 1, got {scenario_number!r}")
    lookback_years = _check_lookback(lookback_years)
    trades = tuple(trades)
    buy_tickers = [t.buy_ticker for t in trades]
    prepared = _prepare(holdings, series, benchmark, buy_tickers, now)

    end = prepared.session
    start = _years_before(end, lookback_years)
    result = simulate(
        prepared.holdings,
        trades,
        prepared.series,
        start,
        end,
        prepared.session,
        benchmark=benchmark,
    )
    session_text = prepared.session.isoformat()
    context = _context(
        prepared,
        result.performance_window,
        result.risk_window,
        benchmark,
        _backtest_assumptions(prepared.session) + (LEGS.format(session_text),),
    )
    after_hash = holdings_hash((p.ticker, p.shares) for p in result.after.positions)
    return EngineResult(
        base_portfolio_hash=prepared.base_hash,
        scenarios={CURRENT: prepared.base_hash, f"realloc:{scenario_number}": after_hash},
        context=context,
        result=result,
        warnings=prepared.warnings + result.warnings,
    )
