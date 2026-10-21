"""Tool handlers: validated arguments in, a `ToolResult` envelope out (PLAN section 7).

A handler fetches prices through the market-data service, calls one engine entry point
(`run_valuation`, `run_analysis`, `run_comparison`, `run_reallocation`) and arranges what the
engine returned. It adds no formula and rounds nothing: every figure is the engine's own value, and
only `FieldCollector.add` writes a figure, so each one carries its metadata.

Unavailable values (PLAN section 6, edge cases) stay in `results` as `null`, never omitted and
never zero-filled: performance metrics when the performance window is unavailable (warning
`PERFORMANCE_UNAVAILABLE`), every risk contribution when the portfolio variance is zero
(`ZERO_VARIANCE`), and beta and correlation when undefined. A `null` has no metadata, because it
is not a figure, and so it cannot be cited; the envelope's warnings say why it is missing.

Holdings are read through a `get_holdings` callable and never written; a simulation runs on the
engine's in-memory copy. Prices come from the same service the dashboard uses (its cache may be
updated; nothing else is).

Fetch windows only limit what is downloaded. The engine alone picks the valuation session and the
windows, and reports every shortening as a warning. A summary fetches the last 15 sessions; the
lookback tools fetch the lookback plus a 14-day margin.

Errors. Engine errors keep their own codes. A provider that does not know a ticker is
`UNKNOWN_TICKER`; a provider that is down or rate limiting is `DATA_UNAVAILABLE`. A ticker the
validator rejects (a buy ticker or a custom benchmark) is `UNKNOWN_TICKER` with the validator's
message, unless the validator says it could not verify the ticker right now (a
`VerificationUnavailable` message: an outage, a rate limit or stale metadata), which is
`DATA_UNAVAILABLE` like any other outage. A figure that cannot be represented, including a
positive share count that underflows float64 to zero, is `CALCULATION_ERROR`. Anything else is a
bug and is not caught.

Warnings. The envelope carries the entry point's warnings plus the metric-level `Risk` and
`Comparison` warnings that explain a missing or zero figure. In a simulation a risk warning that
only one side raised starts with "Before: " or "After: ".

`top_correlated_pairs` ranks the pairs of held tickers by correlation, highest first, ties in
holding order, at most `TOP_PAIRS`; a pair whose correlation is undefined is skipped.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from copilot.domain import Holding
from copilot.engine.alignment import DATA_UNAVAILABLE, EngineError, EngineWarning
from copilot.engine.analysis import (
    CURRENT,
    Analysis,
    _years_before,
    run_analysis,
    run_comparison,
    run_reallocation,
    run_valuation,
)
from copilot.engine.benchmark import Comparison
from copilot.engine.concentration import Concentration
from copilot.engine.context import EngineResult
from copilot.engine.performance import Performance
from copilot.engine.risk import Risk
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import (
    MarketDataError,
    ProviderUnavailable,
    RateLimited,
    UnknownTicker,
)
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import UnsupportedTickerError
from copilot.tools.envelope import (
    CALCULATION_ERROR,
    UNKNOWN_TICKER,
    ScenarioInfo,
    ToolResult,
)
from copilot.tools.field_metadata import FieldCollector, Segment
from copilot.tools.schemas import (
    LOOKBACK_YEARS,
    AnalyzePortfolioRiskArgs,
    CompareWithBenchmarkArgs,
    SimulateReallocationArgs,
)
from copilot.validation import TickerValidator, VerificationUnavailable

SUMMARY_SESSIONS = 15
_SUMMARY_CALENDAR_DAYS = 40
FETCH_MARGIN_DAYS = 14
TOP_PAIRS = 3

CURRENT_LABEL = "Current saved holdings"
REALLOCATION_LABEL = "Hypothetical reallocation (saved holdings unchanged)"


@dataclass(frozen=True)
class ToolDeps:
    """What the tools may use. There is no repository here: holdings are only readable."""

    get_holdings: Callable[[], Sequence[Holding]]
    service: MarketDataService
    validator: TickerValidator
    benchmark: str  # the portfolio's own benchmark, trusted
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class Call:
    deps: ToolDeps
    holdings: tuple[Holding, ...]
    now: datetime
    scenario_number: int  # the number a simulation made by this call would get


class ToolFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _failing_as_codes(action: Callable[[], ToolResult]) -> ToolResult:
    try:
        return action()
    except ToolFailure as exc:
        return ToolResult.failure(exc.code, str(exc))
    except EngineError as exc:
        return ToolResult.failure(exc.code, str(exc))
    except (UnknownTicker, UnsupportedTickerError) as exc:
        return ToolResult.failure(UNKNOWN_TICKER, str(exc))
    except (RateLimited, ProviderUnavailable) as exc:
        return ToolResult.failure(
            DATA_UNAVAILABLE, f"Market data is unavailable right now ({type(exc).__name__})."
        )
    except MarketDataError as exc:
        return ToolResult.failure(DATA_UNAVAILABLE, f"Market data is unavailable: {exc}")
    except (ValueError, OverflowError) as exc:
        return ToolResult.failure(CALCULATION_ERROR, str(exc))


def _check_tickers(call: Call, tickers: Iterable[str]) -> None:
    """Tickers the portfolio does not already hold, and that are not the trusted default
    benchmark, must pass the validator."""
    trusted = {call.deps.benchmark, *(h.ticker for h in call.holdings)}
    for ticker in dict.fromkeys(tickers):
        if ticker in trusted:
            continue
        rejection = call.deps.validator.check(ticker)
        if rejection is not None:
            unverifiable = isinstance(rejection, VerificationUnavailable)
            raise ToolFailure(DATA_UNAVAILABLE if unverifiable else UNKNOWN_TICKER, rejection)


def _fetch(call: Call, extra: Sequence[str], benchmark: str, years: int | None):
    latest = latest_completed_session(call.now)
    if years is None:
        recent = consecutive_sessions(latest - timedelta(days=_SUMMARY_CALENDAR_DAYS), latest)
        start = recent[-SUMMARY_SESSIONS]
    else:
        start = _years_before(latest, years) - timedelta(days=FETCH_MARGIN_DAYS)
    tickers = list(dict.fromkeys([h.ticker for h in call.holdings] + list(extra) + [benchmark]))
    return call.deps.service.get_series(tickers, start, latest)


def _shares(value: Decimal | Fraction, ticker: str) -> float:
    """The correctly rounded float64 of an exact positive share count. A count that overflows,
    or underflows to zero (a held position is never reported as 0 shares), is refused."""
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"The share count of {ticker} is not representable as a number.") from exc
    if result == 0.0:
        raise ValueError(f"The share count of {ticker} is too small to represent as a number.")
    return result


def _unique(warnings: Iterable[EngineWarning]) -> tuple[EngineWarning, ...]:
    return tuple(dict.fromkeys(warnings))


def _envelope(
    engine: EngineResult,
    collector: FieldCollector,
    labels: dict[str, str],
    extra_warnings: Iterable[EngineWarning] = (),
) -> ToolResult:
    return ToolResult(
        ok=True,
        base_portfolio_hash=engine.base_portfolio_hash,
        context=engine.context,
        scenarios={
            scenario_id: ScenarioInfo(scenario_hash, labels[scenario_id])
            for scenario_id, scenario_hash in engine.scenarios.items()
        },
        results=collector.results,
        fields=collector.fields,
        warnings=_unique([*engine.warnings, *extra_warnings]),
    )


def _add(
    collector: FieldCollector,
    path: tuple[Segment, ...],
    value: int | float,
    metric: str,
    unit: str,
    scenario_id: str,
    window_kind: str,
) -> None:
    collector.add(
        path, value, metric=metric, unit=unit, scenario_id=scenario_id, window_kind=window_kind
    )


def _add_or_null(
    collector: FieldCollector,
    path: tuple[Segment, ...],
    value: int | float | None,
    metric: str,
    unit: str,
    scenario_id: str,
    window_kind: str,
) -> None:
    """A figure, or `null` (no metadata) when the engine has no value."""
    if value is None:
        collector.add_null(path)
    else:
        _add(collector, path, value, metric, unit, scenario_id, window_kind)


def _weight_fields(
    c: FieldCollector, prefix: tuple[Segment, ...], sid: str, weights: dict[str, float]
) -> None:
    for ticker, weight in weights.items():
        _add(c, (*prefix, "weight", ticker), weight, f"weight.{ticker}", "pct", sid, "valuation")


def _concentration_fields(
    c: FieldCollector, prefix: tuple[Segment, ...], sid: str, concentration: Concentration
) -> None:
    for name, value, unit in (
        ("largest_weight", concentration.largest_weight, "pct"),
        ("top3_weight", concentration.top3_weight, "pct"),
        ("hhi", concentration.hhi, "ratio"),
        ("effective_positions", concentration.effective_positions, "positions"),
    ):
        _add(c, (*prefix, name), value, name, unit, sid, "valuation")


def _performance_fields(
    c: FieldCollector,
    prefix: tuple[Segment, ...],
    sid: str,
    performance: Performance | None,
    metric_prefix: str = "",
) -> None:
    for name in ("total_return", "annualized_return", "max_drawdown"):
        value = None if performance is None else getattr(performance, name)
        _add_or_null(c, (*prefix, name), value, metric_prefix + name, "pct", sid, "performance")


def _risk_fields(
    c: FieldCollector,
    prefix: tuple[Segment, ...],
    sid: str,
    risk: Risk,
    performance: Performance | None,
    concentration: Concentration,
    weights: dict[str, float],
) -> None:
    _add(
        c,
        (*prefix, "annualized_volatility"),
        risk.volatility,
        "annualized_volatility",
        "pct",
        sid,
        "risk",
    )
    _performance_fields(c, prefix, sid, performance)
    _concentration_fields(c, prefix, sid, concentration)
    _weight_fields(c, prefix, sid, weights)
    for ticker in weights:
        rc = None if risk.risk_contributions is None else risk.risk_contributions[ticker]
        _add_or_null(
            c,
            (*prefix, "risk_contribution", ticker),
            rc,
            f"risk_contribution.{ticker}",
            "pct",
            sid,
            "risk",
        )


def _top_pairs(risk: Risk) -> list[tuple[str, str, float]]:
    tickers = list(risk.correlations)
    pairs = [
        (a, b, risk.correlations[a][b])
        for i, a in enumerate(tickers)
        for b in tickers[i + 1 :]
        if risk.correlations[a][b] is not None
    ]
    pairs.sort(key=lambda p: -p[2])  # stable: ties stay in holding order
    return pairs[:TOP_PAIRS]


def get_portfolio_summary(call: Call, args) -> ToolResult:
    def run() -> ToolResult:
        series = _fetch(call, (), call.deps.benchmark, None)
        engine = run_valuation(call.holdings, series, benchmark=call.deps.benchmark, now=call.now)
        value = engine.result
        c = FieldCollector()
        sid = CURRENT
        _add(c, ("total_value",), value.total_value, "total_value", "usd", sid, "valuation")
        for p in value.positions:
            t = p.ticker
            _add(c, ("shares", t), _shares(p.shares, t), f"shares.{t}", "shares", sid, "valuation")
            _add(c, ("price", t), p.price, f"price.{t}", "usd", sid, "valuation")
            _add(c, ("value", t), p.value, f"value.{t}", "usd", sid, "valuation")
        _weight_fields(c, (), sid, {p.ticker: p.weight for p in value.positions})
        return _envelope(engine, c, {CURRENT: CURRENT_LABEL})

    return _failing_as_codes(run)


def analyze_portfolio_risk(call: Call, args: AnalyzePortfolioRiskArgs) -> ToolResult:
    def run() -> ToolResult:
        years = LOOKBACK_YEARS[args.lookback]
        series = _fetch(call, (), call.deps.benchmark, years)
        engine: EngineResult[Analysis] = run_analysis(
            call.holdings,
            series,
            benchmark=call.deps.benchmark,
            lookback_years=years,
            now=call.now,
        )
        a = engine.result
        c = FieldCollector()
        sid = CURRENT
        weights = {p.ticker: p.weight for p in a.valuation.positions}
        _risk_fields(c, (), sid, a.risk, a.performance, a.concentration, weights)
        for x, y, correlation in _top_pairs(a.risk):
            _add(
                c,
                ("top_correlated_pairs", f"{x}/{y}"),
                correlation,
                f"correlation.{x}/{y}",
                "ratio",
                sid,
                "risk",
            )
        for cov in a.coverage:
            for name in ("candidate_returns", "valid_returns", "missing_returns"):
                _add(
                    c,
                    ("coverage", cov.ticker, name),
                    getattr(cov, name),
                    f"{name}.{cov.ticker}",
                    "count",
                    sid,
                    "risk",
                )
        return _envelope(engine, c, {CURRENT: CURRENT_LABEL}, a.risk.warnings)

    return _failing_as_codes(run)


def compare_with_benchmark(call: Call, args: CompareWithBenchmarkArgs) -> ToolResult:
    def run() -> ToolResult:
        benchmark = args.benchmark or call.deps.benchmark
        _check_tickers(call, [benchmark])
        years = LOOKBACK_YEARS[args.lookback]
        series = _fetch(call, (), benchmark, years)
        engine: EngineResult[Comparison] = run_comparison(
            call.holdings, series, benchmark=benchmark, lookback_years=years, now=call.now
        )
        r = engine.result
        c = FieldCollector()
        sid = CURRENT
        for side, vol, perf, metric_prefix in (
            ("portfolio", r.portfolio_volatility, r.portfolio_performance, ""),
            ("benchmark", r.benchmark_volatility, r.benchmark_performance, "benchmark_"),
        ):
            _add(
                c,
                (side, "annualized_volatility"),
                vol,
                metric_prefix + "annualized_volatility",
                "pct",
                sid,
                "risk",
            )
            _performance_fields(c, (side,), sid, perf, metric_prefix)
        _add_or_null(c, ("beta",), r.beta, "beta", "ratio", sid, "risk")
        _add_or_null(c, ("correlation",), r.correlation, "correlation", "ratio", sid, "risk")
        return _envelope(engine, c, {CURRENT: CURRENT_LABEL}, r.warnings)

    return _failing_as_codes(run)


def _side_warnings(before: Risk, after: Risk) -> list[EngineWarning]:
    b = {(w.code, w.message): w for w in before.warnings}
    a = {(w.code, w.message): w for w in after.warnings}
    out = []
    for key in dict.fromkeys([*b, *a]):
        if key in b and key in a:
            out.append(b[key])
        elif key in b:
            out.append(EngineWarning(b[key].code, f"Before: {b[key].message}"))
        else:
            out.append(EngineWarning(a[key].code, f"After: {a[key].message}"))
    return out


def simulate_reallocation(call: Call, args: SimulateReallocationArgs) -> ToolResult:
    def run() -> ToolResult:
        trades = [t.to_trade() for t in args.trades]
        _check_tickers(call, [t.buy_ticker for t in trades])
        years = LOOKBACK_YEARS[args.lookback]
        series = _fetch(call, [t.buy_ticker for t in trades], call.deps.benchmark, years)
        engine = run_reallocation(
            call.holdings,
            trades,
            series,
            benchmark=call.deps.benchmark,
            lookback_years=years,
            now=call.now,
            scenario_number=call.scenario_number,
        )
        sim = engine.result
        after_id = f"realloc:{call.scenario_number}"
        c = FieldCollector()
        for i, t in enumerate(sim.trades):
            for name, value, unit in (
                ("shares_sold", _shares(t.shares_sold, t.sell_ticker), "shares"),
                ("sell_price", t.sell_price, "usd"),
                ("proceeds", t.proceeds, "usd"),
                ("shares_bought", _shares(t.shares_bought, t.buy_ticker), "shares"),
                ("buy_price", t.buy_price, "usd"),
            ):
                _add(
                    c, ("trades", i, name), value, f"trade.{i}.{name}", unit, after_id, "valuation"
                )
            c.add_text(("trades", i, "sell_ticker"), t.sell_ticker)
            c.add_text(("trades", i, "buy_ticker"), t.buy_ticker)
        for side, sid, scenario in (
            ("before", CURRENT, sim.before),
            ("after", after_id, sim.after),
        ):
            _add(
                c,
                (side, "total_value"),
                scenario.total_value,
                "total_value",
                "usd",
                sid,
                "valuation",
            )
            for p in scenario.positions:
                t = p.ticker
                _add(
                    c,
                    (side, "shares", t),
                    _shares(p.shares, t),
                    f"shares.{t}",
                    "shares",
                    sid,
                    "valuation",
                )
                _add(c, (side, "value", t), p.value, f"value.{t}", "usd", sid, "valuation")
            _risk_fields(
                c,
                (side,),
                sid,
                scenario.risk,
                scenario.performance,
                scenario.concentration,
                {p.ticker: p.weight for p in scenario.positions},
            )
        return _envelope(
            engine,
            c,
            {CURRENT: CURRENT_LABEL, after_id: REALLOCATION_LABEL},
            _side_warnings(sim.before.risk, sim.after.risk),
        )

    return _failing_as_codes(run)
