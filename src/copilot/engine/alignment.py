"""Alignment, coverage, risk and performance windows, and the valuation session
(PLAN section 6, rules 2-5).

Three functions, each explaining its own result with warnings:

* `align` - the risk window: returns common to every ticker, plus a per-ticker coverage report.
* `performance_window` - the latest continuous run of common prices ending at the window end.
* `valuation_session` - the latest completed XNYS session every ticker has a bar for.

`start` and `end` are inclusive calendar dates. `start` moves forward to the first XNYS session in
the interval and `end` moves back to the last. The first session is the base price; returns dated
on or before it are excluded. The requested end is never moved inside these functions: a ticker
with no bar there loses that return, and performance becomes unavailable. A caller that wants an
earlier endpoint takes it from `valuation_session` and reruns.

Nothing here estimates, carries over, or substitutes a price. A bar in a `PriceSeries` always
carries both a raw and an adjusted close, so a bar's presence means the raw close needed for
valuation exists too.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd

from copilot.engine.returns import session_returns
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import PriceSeries

MIN_RISK_OBSERVATIONS = 60
MIN_PERFORMANCE_SESSIONS = 60
MAX_VALUATION_AGE = 5

WINDOW_SHORTENED = "WINDOW_SHORTENED"
DROPPED_OBSERVATIONS = "DROPPED_OBSERVATIONS"
DATA_QUALITY = "DATA_QUALITY"
PERFORMANCE_SUBWINDOW = "PERFORMANCE_SUBWINDOW"
PERFORMANCE_UNAVAILABLE = "PERFORMANCE_UNAVAILABLE"
VALUATION_SESSION_FALLBACK = "VALUATION_SESSION_FALLBACK"
INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"


class EngineError(Exception):
    """A result that cannot be computed. `code` is the stable error code for tool envelopes."""

    code: str


class InsufficientHistory(EngineError):
    """Fewer than 60 common return observations remain in the risk window."""

    code = INSUFFICIENT_HISTORY


class DataUnavailable(EngineError):
    """No common completed session within 5 sessions of the latest completed session."""

    code = DATA_UNAVAILABLE


@dataclass(frozen=True)
class EngineWarning:
    """One warning per code. Messages name the affected tickers, dates and counts."""

    code: str
    message: str


@dataclass(frozen=True)
class RiskWindow:
    """First and last retained common return dates, and how many returns were retained."""

    start: date
    end: date
    observations: int


@dataclass(frozen=True)
class PerformanceWindow:
    """A continuous run of common price sessions. `start` is the base price (V_0)."""

    start: date
    end: date
    sessions: int


@dataclass(frozen=True)
class TickerCoverage:
    """Candidate returns are the sessions strictly after the coverage base through the end."""

    ticker: str
    candidate_returns: int
    valid_returns: int
    missing_returns: int


@dataclass(frozen=True, eq=False)
class Alignment:
    returns: pd.DataFrame  # one column per ticker (input order), indexed by common return date
    risk_window: RiskWindow
    coverage: tuple[TickerCoverage, ...]
    warnings: tuple[EngineWarning, ...]


@dataclass(frozen=True, eq=False)
class PerformanceResult:
    window: PerformanceWindow | None
    returns: pd.DataFrame | None  # returns dated after the base, None when unavailable
    warnings: tuple[EngineWarning, ...]


@dataclass(frozen=True)
class ValuationSession:
    session: date
    sessions_back: int  # XNYS sessions before the latest completed session
    warnings: tuple[EngineWarning, ...]


def _validated(series: Sequence[PriceSeries]) -> tuple[PriceSeries, ...]:
    series = tuple(series)
    if not series:
        raise ValueError("at least one price series is required")
    tickers = [s.ticker for s in series]
    duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicates:
        raise ValueError(f"duplicate tickers: {duplicates}")
    return series


def _window_sessions(start: date, end: date) -> tuple[date, ...]:
    sessions = consecutive_sessions(start, end)  # raises ValueError for start > end
    if not sessions:
        raise ValueError(f"no XNYS session between {start} and {end}")
    return sessions


def _coverage_base(
    series: Sequence[PriceSeries], sessions: Sequence[date]
) -> tuple[date, list[str]]:
    """The later of the first requested session and the latest first price date.

    The second value names the tickers whose later-starting history moved the base, and is empty
    when the base is the first requested session.
    """
    latest_first = max(s.first_date for s in series)
    if latest_first <= sessions[0]:
        return sessions[0], []
    return latest_first, [s.ticker for s in series if s.first_date == latest_first]


def _names(tickers: Sequence[str]) -> str:
    return ", ".join(tickers)


def _shortened_warning(late: Sequence[str], base: date, detail: str) -> EngineWarning:
    return EngineWarning(
        WINDOW_SHORTENED,
        f"{detail} because the earliest available price for {_names(late)} is {base}.",
    )


def align(series: Sequence[PriceSeries], start: date, end: date) -> Alignment:
    """Returns common to every ticker over the window, with coverage and warnings.

    Raises `InsufficientHistory` when fewer than 60 common returns remain, including zero.
    """
    series = _validated(series)
    sessions = _window_sessions(start, end)
    base, late = _coverage_base(series, sessions)
    candidates = pd.DatetimeIndex([d for d in sessions if d > base])

    # session_returns keeps only consecutive-session returns; a missing bar is NaN here, never a
    # filled price. Dropping a NaN row removes one observation from the common set.
    frame = pd.DataFrame({s.ticker: session_returns(s).reindex(candidates) for s in series})
    common = frame.dropna()
    if len(common) < MIN_RISK_OBSERVATIONS:
        raise InsufficientHistory(
            f"{len(common)} common return observations between {sessions[0]} and {sessions[-1]}; "
            f"at least {MIN_RISK_OBSERVATIONS} are required."
        )

    candidate_count = len(candidates)
    valid_counts = frame.notna().sum()
    coverage = tuple(
        TickerCoverage(
            ticker=s.ticker,
            candidate_returns=candidate_count,
            valid_returns=int(valid_counts[s.ticker]),
            missing_returns=candidate_count - int(valid_counts[s.ticker]),
        )
        for s in series
    )
    risk_window = RiskWindow(common.index[0].date(), common.index[-1].date(), len(common))

    warnings: list[EngineWarning] = []
    if late:
        warnings.append(_shortened_warning(late, base, f"Window shortened to {risk_window.start}"))
    missing = [c for c in coverage if c.missing_returns > 0]
    if missing:
        listed = ", ".join(f"{c.ticker} {c.missing_returns}" for c in missing)
        warnings.append(
            EngineWarning(
                DROPPED_OBSERVATIONS,
                f"Candidate returns without a valid return, of {candidate_count} from {base} "
                f"to {sessions[-1]}: {listed}. Each missing return date is counted once.",
            )
        )
    # Strictly more than 2%, compared in integers so 3 of 150 (exactly 2%) is not flagged.
    poor = [c for c in missing if c.missing_returns * 50 > c.candidate_returns]
    if poor:
        listed = ", ".join(
            f"{c.ticker} ({c.missing_returns} of {c.candidate_returns}, "
            f"{c.missing_returns / c.candidate_returns:.1%})"
            for c in poor
        )
        warnings.append(
            EngineWarning(DATA_QUALITY, f"More than 2% of candidate returns are missing: {listed}.")
        )

    return Alignment(common.copy(), risk_window, coverage, tuple(warnings))


def performance_window(series: Sequence[PriceSeries], start: date, end: date) -> PerformanceResult:
    """The latest continuous run of sessions ending at `end` where every ticker has a price.

    Fewer than 60 price sessions (the base price included) gives `window=None` and
    PERFORMANCE_UNAVAILABLE. This is independent of the 60-observation risk minimum.
    """
    series = _validated(series)
    sessions = _window_sessions(start, end)
    index = pd.DatetimeIndex(sessions)
    priced = {s.ticker: index.isin(s.to_frame().index) for s in series}
    all_priced = pd.DataFrame(priced).all(axis=1).to_numpy()

    first_in_run = len(sessions)
    while first_in_run > 0 and all_priced[first_in_run - 1]:
        first_in_run -= 1
    run_length = len(sessions) - first_in_run

    # The session that stops the run: the end itself when it is unpriced, else the one before it.
    if run_length == 0:
        blocker = len(sessions) - 1
    else:
        blocker = first_in_run - 1 if first_in_run > 0 else None
    blocked_by = [t for t in priced if not priced[t][blocker]] if blocker is not None else []

    if run_length < MIN_PERFORMANCE_SESSIONS:
        if blocker is None:
            reason = f"the window has only {run_length} sessions"
        else:
            reason = f"{_names(blocked_by)} has no price on {sessions[blocker]}"
        message = (
            f"Performance unavailable: {reason}; the continuous run ending {sessions[-1]} has "
            f"{run_length} price sessions, fewer than {MIN_PERFORMANCE_SESSIONS}."
        )
        return PerformanceResult(None, None, (EngineWarning(PERFORMANCE_UNAVAILABLE, message),))

    run = sessions[first_in_run:]
    window = PerformanceWindow(run[0], run[-1], len(run))
    run_returns = pd.DatetimeIndex(run[1:])
    frame = pd.DataFrame({s.ticker: session_returns(s).reindex(run_returns) for s in series})

    base, late = _coverage_base(series, sessions)
    warnings: list[EngineWarning] = []
    if late:
        warnings.append(_shortened_warning(late, base, f"Performance window starts {window.start}"))
    if window.start > base:
        warnings.append(
            EngineWarning(
                PERFORMANCE_SUBWINDOW,
                f"Performance shown for {window.start} to {window.end} because "
                f"{_names(blocked_by)} has no price on {sessions[blocker]}.",
            )
        )
    return PerformanceResult(window, frame, tuple(warnings))


def valuation_session(
    series: Sequence[PriceSeries], now: datetime | None = None
) -> ValuationSession:
    """The latest completed XNYS session on which every ticker has a bar.

    Age is counted in XNYS sessions from the latest completed session (age 0): age 0 carries no
    warning, ages 1-5 are accepted with VALUATION_SESSION_FALLBACK, and age 6 or more, or no
    common session, raises `DataUnavailable`. A session that has not closed is never chosen.
    """
    series = _validated(series)
    latest = latest_completed_session(now)  # raises ValueError for a naive `now`
    bar_dates = {
        s.ticker: {ts.date() for ts in s.to_frame().index if ts.date() <= latest} for s in series
    }
    common = set.intersection(*bar_dates.values())
    if not common:
        raise DataUnavailable(f"No session up to {latest} has a price for every ticker.")

    chosen = max(common)
    age = len(consecutive_sessions(chosen, latest)) - 1
    if age > MAX_VALUATION_AGE:
        raise DataUnavailable(
            f"The latest session every ticker has is {chosen}, {age} sessions before {latest}; "
            f"at most {MAX_VALUATION_AGE} are accepted."
        )
    if age == 0:
        return ValuationSession(chosen, 0, ())

    lagging = [t for t, dates in bar_dates.items() if latest not in dates]
    message = (
        f"Valuation session is {chosen}, {age} sessions before the latest completed session "
        f"{latest}, because {_names(lagging)} has no price on {latest}."
    )
    return ValuationSession(chosen, age, (EngineWarning(VALUATION_SESSION_FALLBACK, message),))
