"""Loads and formats the What-if tab's before/after table. UI-independent: no Streamlit import.

Every figure comes from one `run_reallocation` result, so the before and after sides share the
valuation session, both windows, the data version and the assumptions. Saved holdings are only
read, never written.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from pydantic import ValidationError

from copilot.domain import Holding, Trade
from copilot.engine.alignment import EngineWarning
from copilot.engine.analysis import run_reallocation
from copilot.engine.context import EngineResult
from copilot.engine.reallocation import Reallocation, Scenario
from copilot.market_data.calendar import latest_completed_session
from copilot.market_data.service import MarketDataService
from overview_data import benchmark_for_mode, source_label
from risk_data import _FETCH_MARGIN_DAYS, NOT_AVAILABLE, _years_before, pct

AMOUNT_MODES = {
    "Fraction of the position": "fraction",
    "Number of shares": "shares",
    "Dollar proceeds": "dollars",
}

HYPOTHETICAL_NOTE = (
    "Hypothetical scenario. Your saved holdings are not changed. Both sides use the same "
    "prices, windows and assumptions; the historical figures apply the weights held constant "
    "and rebalanced daily, with no fees, taxes or slippage, and are not your actual returns."
)
DELTA_NOTE = "Changes are computed from unrounded engine values; percentage changes are in points."


class TradeInputError(ValueError):
    """The trade form's text is not a valid trade; the message is safe to show."""


@dataclass(frozen=True, eq=False)
class WhatIfView:
    """One reallocation result for one lookback."""

    lookback_years: int
    reallocation: EngineResult[Reallocation]


@dataclass(frozen=True)
class CompareRow:
    label: str
    before: str
    after: str
    change: str
    basis: str  # which window the metric is computed on


@dataclass(frozen=True)
class PositionRow:
    ticker: str
    weight_before: str
    weight_after: str
    weight_change: str
    rc_before: str
    rc_after: str
    rc_change: str


def build_trade(sell_ticker: str, buy_ticker: str, mode: str, amount: str) -> Trade:
    """The form's text as a `Trade`. Raises `TradeInputError` with a readable message."""
    if mode not in AMOUNT_MODES.values():
        raise ValueError(f"unknown amount mode {mode!r}")
    if not amount.strip():
        raise TradeInputError("Enter an amount to sell.")
    try:
        return Trade(sell_ticker=sell_ticker, buy_ticker=buy_ticker, **{mode: amount.strip()})
    except ValidationError as exc:
        raise TradeInputError(
            "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
        ) from exc


def load_whatif(
    holdings: Sequence[Holding],
    app_mode: str,
    service: MarketDataService,
    trade: Trade,
    lookback_years: int,
    now: datetime,
) -> WhatIfView:
    """Fetch the lookback's prices for the holdings, the buy ticker and the benchmark, then run
    the reallocation. The fetch range only limits what is downloaded; the engine picks the
    valuation session and both windows and reports every shortening as a warning."""
    benchmark = benchmark_for_mode(app_mode)
    latest = latest_completed_session(now)
    start = _years_before(latest, lookback_years) - timedelta(days=_FETCH_MARGIN_DAYS)
    tickers = list(dict.fromkeys([h.ticker for h in holdings] + [trade.buy_ticker, benchmark]))
    series = service.get_series(tickers, start, latest)
    return WhatIfView(
        lookback_years,
        run_reallocation(
            holdings, [trade], series, benchmark=benchmark, lookback_years=lookback_years, now=now
        ),
    )


def _delta_points(before: float | None, after: float | None) -> str:
    if before is None or after is None:
        return NOT_AVAILABLE
    points = (after - before) * 100
    return "0.0 pp" if round(points, 1) == 0 else f"{points:+.1f} pp"


def _delta_number(before: float | None, after: float | None, digits: int = 2) -> str:
    if before is None or after is None:
        return NOT_AVAILABLE
    delta = after - before
    return f"{0.0:.{digits}f}" if round(delta, digits) == 0 else f"{delta:+.{digits}f}"


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _pct_row(label: str, before: float | None, after: float | None, basis: str) -> CompareRow:
    return CompareRow(label, pct(before), pct(after), _delta_points(before, after), basis)


def compare_rows(view: WhatIfView) -> list[CompareRow]:
    """Before, after and change for each headline metric, all from the one reallocation."""
    result = view.reallocation.result
    before, after = result.before, result.after
    b_perf, a_perf = before.performance, after.performance
    risk_basis, perf_basis = "risk window", "performance window"

    def perf(field: str) -> tuple[float | None, float | None]:
        return (
            None if b_perf is None else getattr(b_perf, field),
            None if a_perf is None else getattr(a_perf, field),
        )

    return [
        CompareRow(
            "Portfolio value",
            _money(before.total_value),
            _money(after.total_value),
            _delta_number(before.total_value, after.total_value),
            f"raw close on {result.session.isoformat()}",
        ),
        _pct_row(
            "Annualized volatility", before.risk.volatility, after.risk.volatility, risk_basis
        ),
        _pct_row("Total return", *perf("total_return"), perf_basis),
        _pct_row("Annualized return", *perf("annualized_return"), perf_basis),
        _pct_row("Max drawdown", *perf("max_drawdown"), perf_basis),
        _pct_row(
            "Largest position",
            before.concentration.largest_weight,
            after.concentration.largest_weight,
            "positions",
        ),
        CompareRow(
            "Effective number of positions",
            f"{before.concentration.effective_positions:.2f}",
            f"{after.concentration.effective_positions:.2f}",
            _delta_number(
                before.concentration.effective_positions, after.concentration.effective_positions
            ),
            "positions",
        ),
    ]


def _weights(scenario: Scenario) -> dict[str, float]:
    return {p.ticker: p.weight for p in scenario.positions}


def position_rows(view: WhatIfView) -> list[PositionRow]:
    """Weight and risk contribution per ticker before and after. A ticker that is not held on one
    side has weight 0 there and no risk contribution."""
    result = view.reallocation.result
    weights_before, weights_after = _weights(result.before), _weights(result.after)
    rc_before, rc_after = (
        result.before.risk.risk_contributions,
        result.after.risk.risk_contributions,
    )
    tickers = list(dict.fromkeys([*weights_before, *weights_after]))
    rows = []
    for ticker in tickers:
        w_b, w_a = weights_before.get(ticker, 0.0), weights_after.get(ticker, 0.0)
        c_b = None if rc_before is None else rc_before.get(ticker)
        c_a = None if rc_after is None else rc_after.get(ticker)
        rows.append(
            PositionRow(
                ticker,
                pct(w_b),
                pct(w_a),
                _delta_points(w_b, w_a),
                pct(c_b),
                pct(c_a),
                _delta_points(c_b, c_a),
            )
        )
    return rows


def _quantity(value: Fraction) -> str:
    """Four decimal places from the exact share count, without going through float."""
    return f"{Decimal(value.numerator) / Decimal(value.denominator):,.4f}"


def scenario_warnings(view: WhatIfView) -> list[tuple[str | None, EngineWarning]]:
    """Every warning behind the displayed figures, each distinct (scope, code, message) once.

    The envelope's warnings apply to the whole scenario (scope None). The metric-level risk
    warnings belong to one side: a warning that both sides raise is scoped "Before and after".
    """
    result = view.reallocation
    shown: list[tuple[str | None, EngineWarning]] = [(None, w) for w in result.warnings]
    seen = {(w.code, w.message) for _, w in shown}
    before = {(w.code, w.message): w for w in result.result.before.risk.warnings}
    after = {(w.code, w.message): w for w in result.result.after.risk.warnings}
    for key in dict.fromkeys([*before, *after]):
        if key in seen:
            continue
        scope = (
            "Before and after"
            if key in before and key in after
            else ("Before" if key in before else "After")
        )
        shown.append((scope, before.get(key) or after[key]))
    return shown


def has_negative_risk_contribution(view: WhatIfView) -> bool:
    """Whether any risk contribution, on either side, is negative (an offsetting contribution)."""
    result = view.reallocation.result
    return any(
        value < 0
        for scenario in (result.before, result.after)
        if scenario.risk.risk_contributions is not None
        for value in scenario.risk.risk_contributions.values()
    )


def provenance_line(view: WhatIfView, app_mode: str) -> str:
    """Source (labelled synthetic in demo mode) and data-version fetch date(s)."""
    fetched = sorted(
        {d.fetched_at.astimezone(UTC).date() for d in view.reallocation.context.data_version}
    )
    dates = (
        fetched[0].isoformat()
        if len(fetched) == 1
        else f"{fetched[0].isoformat()} to {fetched[-1].isoformat()}"
    )
    return f"Data version {dates} · {source_label(app_mode)}"


def trade_lines(view: WhatIfView) -> list[str]:
    """What the trade did, at the raw close on the valuation session."""
    session = view.reallocation.result.session.isoformat()
    return [
        f"Sell {_quantity(t.shares_sold)} {t.sell_ticker} at {_money(t.sell_price)} "
        f"= {_money(t.proceeds)}; buy {_quantity(t.shares_bought)} {t.buy_ticker} at "
        f"{_money(t.buy_price)} (raw close, {session})."
        for t in view.reallocation.result.trades
    ]


def window_lines(view: WhatIfView) -> list[str]:
    """The actual analysis dates shared by the before and after sides."""
    context = view.reallocation.context
    risk, performance = context.risk_window, context.performance_window
    return [
        f"Valuation session {context.valuation_session.isoformat()} (raw close).",
        f"Risk window (volatility, risk contribution): {risk.start.isoformat()} to "
        f"{risk.end.isoformat()}, {risk.observations} daily returns.",
        "Performance window (return, drawdown): unavailable."
        if performance is None
        else f"Performance window (return, drawdown): {performance.start.isoformat()} to "
        f"{performance.end.isoformat()}, {performance.sessions} price sessions.",
    ]
