"""Hypothetical performance over the continuous performance window (PLAN section 6, "Hypothetical
return" and "Max drawdown" rows, data rule 3).

    r_p,t     = sum_i w_i x r_i,t                    constant weights, rebalanced daily
    V_0       = 1 ;  V_t = V_{t-1} x (1 + r_p,t)
    total     = V_T - 1
    max DD    = min_t (V_t / max_{s<=t} V_s - 1)     over V_0..V_T, V_0 included
    annualized = V_T ** (365.25 / calendar_days) - 1
    calendar_days = (window.end - window.start).days, base session to last session

`window` and `returns` are the two halves of a `PerformanceResult` from `copilot.engine.alignment`
(`window.start` is the base session, `returns` has one row per later session). The 60-session
eligibility rule belongs to `performance_window()`; this function does not re-apply it.

A path with a gap cannot be compounded without silently erasing the missing days, so any input that
is not exactly one finite return per ticker per session after the base is refused. No value is
estimated, carried over or substituted, and the inputs are never modified.

Error contract. Every refusal is a plain `ValueError`, and `performance()` returns finite numbers or
raises: it never returns inf, NaN or a partial result. Checks run in this order and the first
failure is raised, with the text the tests pin:

1. Weights: a non-finite weight (ticker, "non-finite"); a negative weight (ticker, "negative");
   tickers that differ from the return columns; |sum(w) - 1| > 1e-9 ("sum"). Weights are used as
   given, not renormalized, and a weight of exactly 0 is valid.
2. Window: fewer than two sessions (no return observation), or a window that is not a run of
   consecutive XNYS sessions of the stated length, including one with no session in it at all
   (a weekend). The message contains "window" and the window dates.
3. Dates: a duplicate date ("duplicate"); a date that is the base or outside base..end; a session
   with no row. Each names the date.
4. Values, in date order then column order, for every column whatever its weight: NaN (a gap:
   ticker and date); +/-inf (ticker, date, "non-finite").
5. Growth: the first V_t that is not finite ("growth" and the date).
6. Annualization: a result that does not fit in float64 ("annualized return").

Growth that falls below float64 is not an error and there is no underflow-rejection policy. Each
reported V_t is the float64 nearest to the running product, so it is 0.0 only when float64
rounding produces zero (positive subnormals are kept), and the running product itself is carried
as a normalized mantissa and an integer exponent (`_growth`), so a trough below float64 does not
by itself erase a later recovery. Recovery is not guaranteed exact in general, because the
mantissa is rounded at every step; it is exact when the factors are powers of two (the
550 x -75% then 550 x +300% regression). Total and annualized return are computed from the
reported float64 V_T, so a V_T that rounds to 0.0 gives total -1 and annualized -1.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from copilot.engine.alignment import PerformanceWindow
from copilot.market_data.calendar import consecutive_sessions

WEIGHT_SUM_TOLERANCE = 1e-9  # absolute, on |sum(w) - 1|
DAYS_PER_YEAR = 365.25


@dataclass(frozen=True, eq=False)
class Performance:
    """Growth of 1 over the window, indexed by session date (`growth[0]` is V_0 = 1 on the base)."""

    growth: pd.Series
    total_return: float
    annualized_return: float
    max_drawdown: float


def _label(ts: pd.Timestamp) -> str:
    return ts.date().isoformat() if ts == ts.normalize() else str(ts)


def _check_weights(weights: Mapping[str, float], columns: list[str]) -> None:
    for ticker, weight in weights.items():
        if not math.isfinite(weight):
            raise ValueError(f"The weight for {ticker} is non-finite ({weight}).")
    for ticker, weight in weights.items():
        if weight < 0:
            raise ValueError(f"The weight for {ticker} is negative ({weight}).")
    duplicated = sorted({c for c in columns if columns.count(c) > 1})
    if duplicated:
        raise ValueError(f"Duplicate return columns: {duplicated}.")
    unweighted = sorted(set(columns) - set(weights))
    unmatched = sorted(set(weights) - set(columns))
    if unweighted or unmatched:
        raise ValueError(
            f"Weights and return columns must name the same tickers; no weight for {unweighted}, "
            f"no returns for {unmatched}."
        )
    try:
        total = math.fsum(weights.values())
    except OverflowError:  # finite weights whose sum exceeds float64
        raise ValueError(
            f"The weights sum to more than float64 can hold, not 1 "
            f"(tolerance {WEIGHT_SUM_TOLERANCE:g})."
        ) from None
    if abs(total - 1.0) > WEIGHT_SUM_TOLERANCE:
        raise ValueError(
            f"The weights sum to {total!r}, not 1 (tolerance {WEIGHT_SUM_TOLERANCE:g})."
        )


def _check_window(window: PerformanceWindow) -> tuple[pd.Timestamp, ...]:
    """The return dates the window implies: every XNYS session after the base through the end."""
    if window.sessions < 2:
        raise ValueError(
            f"The window has {window.sessions} session(s); at least two are needed for a return."
        )
    sessions = consecutive_sessions(window.start, window.end)
    if (
        not sessions  # e.g. a weekend: no XNYS session lies in the window at all
        or sessions[0] != window.start
        or sessions[-1] != window.end
        or len(sessions) != window.sessions
    ):
        raise ValueError(
            f"The window {window.start} to {window.end} ({window.sessions} sessions) is not a run "
            f"of consecutive XNYS sessions."
        )
    return tuple(pd.Timestamp(d) for d in sessions[1:])


def _check_dates(
    returns: pd.DataFrame, expected: tuple[pd.Timestamp, ...], window: PerformanceWindow
) -> None:
    index = returns.index
    if not isinstance(index, pd.DatetimeIndex):
        raise ValueError("The returns must be indexed by session date.")
    duplicated = index[index.duplicated()]
    if len(duplicated):
        raise ValueError(f"The returns contain a duplicate date: {_label(duplicated.min())}.")
    allowed = set(expected)
    outside = sorted(ts for ts in index if ts not in allowed)
    if outside:
        raise ValueError(
            f"The returns contain {_label(outside[0])}, which is not a session after the base "
            f"{window.start} through {window.end}."
        )
    present = set(index)
    missing = [ts for ts in expected if ts not in present]
    if missing:
        raise ValueError(
            f"The returns have no row for {_label(missing[0])}: compounding across a missing "
            f"session would erase its gain or loss."
        )


def _check_values(frame: pd.DataFrame) -> None:
    """Every return must be one finite number, in date order then column order."""
    try:
        values = frame.to_numpy(dtype="float64")
    except (TypeError, ValueError):
        raise ValueError("The returns must be numeric.") from None
    for row, column in zip(*np.nonzero(~np.isfinite(values)), strict=True):
        ticker, when = frame.columns[column], _label(frame.index[row])
        if np.isnan(values[row, column]):
            raise ValueError(f"{ticker} has no return on {when} (a gap).")
        raise ValueError(f"{ticker} has a non-finite return on {when} ({values[row, column]}).")


def _growth(factors: np.ndarray, dates: pd.DatetimeIndex) -> np.ndarray:
    """V_0..V_T from the daily factors 1 + r_p, with V_0 = 1 at `dates[0]`.

    The running product is kept as a normalized mantissa (0.5 <= |m| < 1, or 0) and an integer
    exponent, so it does not lose its scale when it falls below the smallest float64. Each output
    is `ldexp(m, e)`, the float64 nearest to the true running product: it is 0.0 only when float64
    rounding produces zero, and a positive subnormal is kept as one. A product above float64, or a
    factor that is not finite, raises ValueError naming the first date it happens on.
    """
    values = np.empty(len(dates), dtype="float64")
    values[0] = 1.0
    mantissa, exponent = 1.0, 0
    for k, factor in enumerate(factors, start=1):
        try:
            if not math.isfinite(factor):
                raise OverflowError
            factor_mantissa, factor_exponent = math.frexp(float(factor))
            mantissa, product_exponent = math.frexp(mantissa * factor_mantissa)
            exponent += factor_exponent + product_exponent
            values[k] = math.ldexp(mantissa, exponent)
        except OverflowError:
            raise ValueError(
                f"The growth value is not finite on {_label(dates[k])}: it overflows float64."
            ) from None
    return values


def performance(
    weights: Mapping[str, float], window: PerformanceWindow, returns: pd.DataFrame
) -> Performance:
    """Constant-weight growth, total and annualized return, and max drawdown over the window.

    See the module docstring for the formulas and the order of the checks.
    """
    columns = [str(c) for c in returns.columns]
    _check_weights(weights, columns)
    expected = _check_window(window)
    _check_dates(returns, expected, window)
    frame = returns.reindex(pd.DatetimeIndex(expected))
    _check_values(frame)

    weight_vector = np.array([weights[c] for c in columns], dtype="float64")
    with np.errstate(all="ignore"):  # a non-finite factor is reported by _growth, not warned about
        factors = 1.0 + frame.to_numpy(dtype="float64") @ weight_vector

    dates = pd.DatetimeIndex([pd.Timestamp(window.start), *expected])
    values = _growth(factors, dates)

    peaks = np.maximum.accumulate(values)
    max_drawdown = float(np.min(values / peaks - 1.0))
    total_return = float(values[-1] - 1.0)
    calendar_days = (window.end - window.start).days
    try:
        annualized_return = math.pow(float(values[-1]), DAYS_PER_YEAR / calendar_days) - 1.0
    except (OverflowError, ValueError):
        raise ValueError(
            f"The annualized return cannot be computed: growth {float(values[-1])!r} over "
            f"{calendar_days} calendar days does not fit in float64."
        ) from None
    if not math.isfinite(annualized_return):
        raise ValueError("The annualized return is not finite.")

    return Performance(
        growth=pd.Series(values, index=dates, dtype="float64"),
        total_return=total_return,
        annualized_return=annualized_return,
        max_drawdown=max_drawdown,
    )
