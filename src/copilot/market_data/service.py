"""Cached access to price series and security metadata, with freshness and fallback rules.

A ticker's cached fetch is served while it is at most `max_age` old and covers the requested
range. Otherwise the full needed range is refetched in one provider request and swapped in as
the new current fetch. If the provider is rate limited or unavailable, the last complete fetch
is served with a warning; with nothing cached, the provider's error is raised.

Finality: a bar counts as a completed close only if its XNYS session had closed by the time it
was fetched. Bars for sessions still trading are dropped before storing, and any such bar found
in the cache is ignored on reading, so a provisional bar is always treated as missing and is
refetched once its session has closed. This judges finality by the clock and the calendar only.
If a provider still returns a provisional price after the close (for example before its final
closing print is published), that bar is stored and served as the close; nothing here can
detect it, and it is replaced only by a later refetch (after `max_age` or a range extension).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from copilot.market_data.cache import CachedFetch, CachedInfo, PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import (
    MarketDataProvider,
    PriceSeries,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
)

DEFAULT_MAX_AGE = timedelta(hours=12)

STALE_CACHE = "STALE_CACHE"
RANGE_NOT_COVERED = "RANGE_NOT_COVERED"

# Failures that a cached copy may stand in for. UnknownTicker and invalid requests are raised.
_RECOVERABLE = (RateLimited, ProviderUnavailable)


@dataclass(frozen=True)
class DataWarning:
    code: str
    ticker: str
    message: str


@dataclass(frozen=True)
class VersionedSeries:
    """Bars from exactly one stored fetch, limited to the requested range."""

    series: PriceSeries
    fetch_id: str
    fetched_at: datetime
    warnings: tuple[DataWarning, ...] = ()


@dataclass(frozen=True)
class VersionedInfo:
    info: SecurityInfo
    fetched_at: datetime
    warnings: tuple[DataWarning, ...] = ()


class MarketDataService:
    def __init__(
        self,
        provider: MarketDataProvider,
        cache: PriceCache,
        max_age: timedelta = DEFAULT_MAX_AGE,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_age < timedelta(0):
            raise ValueError("max_age must not be negative")
        self._provider = provider
        self._cache = cache
        self._max_age = max_age
        self._clock = clock or (lambda: datetime.now(UTC))

    def get_series(
        self, tickers: Sequence[str], start: date, end: date
    ) -> dict[str, VersionedSeries]:
        """Each ticker's bars from `start` to `end`, each from a single fetch."""
        if isinstance(tickers, str):
            raise TypeError("tickers must be a sequence of tickers, not a single string")
        if start > end:
            raise ValueError(f"start {start} is after end {end}")
        return {ticker: self._get_one(ticker, start, end) for ticker in tickers}

    def get_info(self, ticker: str) -> VersionedInfo:
        """Listing metadata for `ticker`, refreshed under the same age rule as prices."""
        fetch_info = getattr(self._provider, "get_info", None)
        if fetch_info is None:
            raise TypeError(f"{type(self._provider).__name__} does not provide security info")
        now = self._now()
        cached = self._cache.load_info(ticker)
        if cached is not None and not self._expired(cached.fetched_at, now):
            return VersionedInfo(cached.info, cached.fetched_at)
        try:
            info = fetch_info(ticker)
            _check_info(info, ticker)
        except _RECOVERABLE as error:
            if cached is None:
                raise
            return _info_fallback(ticker, cached, error)
        stored = self._cache.store_info(info, now)
        return VersionedInfo(stored.info, stored.fetched_at)

    def _get_one(self, ticker: str, start: date, end: date) -> VersionedSeries:
        now = self._now()
        cached = _completed_fetch(self._cache.load_current(ticker))
        if cached is not None and self._usable(cached, start, end, now):
            return _served(cached, start, end, ())

        # Refetch everything the cached fetch covered as well, so the new fetch replaces it whole.
        fetch_start, fetch_end = start, end
        if cached is not None:
            fetch_start = min(start, cached.requested_start)
            fetch_end = max(end, cached.requested_end)
        try:
            series = self._provider.get_series(ticker, fetch_start, fetch_end)
            _check_series(series, ticker, fetch_start, fetch_end)
        except _RECOVERABLE as error:
            if cached is None or not _has_bars(cached, start, end):
                raise
            warnings = _fallback_warnings(ticker, cached, start, end, now, error)
            return _served(cached, start, end, warnings)
        completed = _completed_bars_only(series, now)
        if completed is None:
            raise ValueError(
                f"no completed {ticker} sessions between {fetch_start} and {fetch_end} yet"
            )
        stored = self._cache.store(completed, fetch_start, fetch_end, now)
        return _served(stored, start, end, ())

    def _usable(self, cached: CachedFetch, start: date, end: date, now: datetime) -> bool:
        """Fresh, asked over the whole range, and holding the range's latest completed session.

        The requested bounds alone are not coverage: a session that had not been published at
        fetch time must trigger a refetch once it completes. Earlier history the provider was
        asked for but did not return (such as before a listing) is not asked for again, and
        gaps inside the series stay gaps.
        """
        if self._expired(cached.fetched_at, now):
            return False
        if not (cached.requested_start <= start and end <= cached.requested_end):
            return False
        needed = _completed_sessions(start, end, now)
        return not needed or needed[-1] <= cached.series.last_date

    def _expired(self, fetched_at: datetime, now: datetime) -> bool:
        return now - fetched_at > self._max_age

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now


def _completed_sessions(start: date, end: date, now: datetime) -> tuple[date, ...]:
    """XNYS sessions from `start` to `end` that had closed by `now`."""
    last = min(end, latest_completed_session(now))
    return consecutive_sessions(start, last) if start <= last else ()


def _check_series(series: object, ticker: str, start: date, end: date) -> None:
    """Reject a provider response that does not answer the request, as a provider failure."""
    if not isinstance(series, PriceSeries):
        raise ProviderUnavailable(f"provider returned {type(series).__name__} for {ticker}")
    if series.ticker != ticker:
        raise ProviderUnavailable(f"provider returned {series.ticker} for {ticker}")
    if series.first_date < start or series.last_date > end:
        raise ProviderUnavailable(
            f"provider returned {ticker} bars {series.first_date}..{series.last_date} "
            f"outside the requested {start}..{end}"
        )


def _completed_fetch(cached: CachedFetch | None) -> CachedFetch | None:
    """A cached fetch reduced to bars whose session had closed when it was fetched.

    The service never stores a provisional bar, but the cache can be written directly, so the
    rule is applied on reading too. A fetch with no completed bar counts as nothing cached.
    """
    if cached is None:
        return None
    series = _completed_bars_only(cached.series, cached.fetched_at)
    if series is None:
        return None
    return cached if series is cached.series else replace(cached, series=series)


def _completed_bars_only(series: PriceSeries, fetched_at: datetime) -> PriceSeries | None:
    """The series without bars for sessions that had not closed at `fetched_at`.

    A bar for a session still trading is a provisional price, not a close. Dropping it makes
    it a missing bar, which the coverage rule refetches once the session closes. Returns None
    if no bar is for a completed session. See the module docstring for the limits of this.
    """
    last_closed = latest_completed_session(fetched_at)
    if series.last_date <= last_closed:
        return series
    frame = series.to_frame().loc[: pd.Timestamp(last_closed)]
    if frame.empty:
        return None
    return PriceSeries(ticker=series.ticker, source=series.source, data=frame)


def _check_info(info: object, ticker: str) -> None:
    if not isinstance(info, SecurityInfo):
        raise ProviderUnavailable(f"provider returned {type(info).__name__} for {ticker} info")
    if info.ticker != ticker:
        raise ProviderUnavailable(f"provider returned info for {info.ticker}, not {ticker}")


def _has_bars(cached: CachedFetch, start: date, end: date) -> bool:
    frame = cached.series.to_frame()
    return not frame.loc[pd.Timestamp(start) : pd.Timestamp(end)].empty


def _served(
    cached: CachedFetch, start: date, end: date, warnings: tuple[DataWarning, ...]
) -> VersionedSeries:
    ticker = cached.series.ticker
    frame = cached.series.to_frame().loc[pd.Timestamp(start) : pd.Timestamp(end)]
    if frame.empty:
        raise ValueError(f"no cached {ticker} bars between {start} and {end}")
    series = PriceSeries(ticker=ticker, source=cached.series.source, data=frame)
    return VersionedSeries(series, cached.fetch_id, cached.fetched_at, warnings)


def _fallback_warnings(
    ticker: str, cached: CachedFetch, start: date, end: date, now: datetime, error: Exception
) -> tuple[DataWarning, ...]:
    warnings = [
        DataWarning(
            STALE_CACHE,
            ticker,
            f"Could not refresh {ticker} ({error}); showing the last complete fetch from "
            f"{cached.fetched_at.isoformat()}.",
        )
    ]
    # Judged from the bars actually held, not from the range the provider was asked for.
    needed = _completed_sessions(start, end, now)
    first, last = cached.series.first_date, cached.series.last_date
    if needed and (needed[0] < first or needed[-1] > last):
        warnings.append(
            DataWarning(
                RANGE_NOT_COVERED,
                ticker,
                f"The cached {ticker} bars run {first}..{last}, which does not cover the "
                f"completed sessions {needed[0]}..{needed[-1]} requested.",
            )
        )
    return tuple(warnings)


def _info_fallback(ticker: str, cached: CachedInfo, error: Exception) -> VersionedInfo:
    warning = DataWarning(
        STALE_CACHE,
        ticker,
        f"Could not refresh {ticker} details ({error}); showing details from "
        f"{cached.fetched_at.isoformat()}.",
    )
    return VersionedInfo(cached.info, cached.fetched_at, (warning,))
