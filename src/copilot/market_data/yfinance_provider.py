"""Daily prices and listing metadata from Yahoo Finance through yfinance.

For local, personal use only: yfinance is unofficial and Yahoo's data is not licensed for
redistribution. Real prices from here must never be committed or shown in the public demo.

Raw and adjusted closes come from a single `history(auto_adjust=False)` request, so they
describe the same fetch. A bar with a missing price is left out as a gap, never filled.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any, Protocol

import pandas as pd
import yfinance as yf
from yfinance import exceptions as yf_exceptions
from yfinance import utils as yf_utils
from yfinance.data import YfData

from copilot.market_data.provider import (
    PRICE_COLUMNS,
    MarketDataError,
    PriceSeries,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)

YFINANCE_SOURCE = "Yahoo Finance via yfinance (unofficial, personal use)"

_YAHOO_COLUMNS = {"Close": "close", "Adj Close": "adj_close"}
_IDENTITY_KEYS = ("quoteType", "exchange", "currency", "longName", "shortName")


class YahooTicker(Protocol):
    """The part of `yfinance.Ticker` this adapter uses."""

    def history(self, **kwargs: Any) -> pd.DataFrame: ...

    def get_info(self) -> dict[str, Any]: ...


def _check_ticker(ticker: str) -> None:
    if not isinstance(ticker, str) or not ticker.strip():
        raise ValueError("ticker must be a non-empty string")


def _text(value: object, *, upper: bool = False) -> str | None:
    """A trimmed string, or `None` when the provider gave nothing usable."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text.upper() if upper else text


class _Observation:
    """What the Yahoo chart response reported, recorded while yfinance parses it."""

    def __init__(self) -> None:
        self.adjusted_close_reported: bool | None = None


# yfinance keeps its error-hiding switch and its parser as module-level state, so a call
# that changes them holds this lock and puts both back afterwards.
_YFINANCE_STATE_LOCK = threading.Lock()


@contextmanager
def _strict_yfinance(observation: _Observation | None = None) -> Iterator[None]:
    """Make yfinance raise instead of returning empty results, and record adjusted-close use.

    By default yfinance hides HTTP and parsing failures and returns empty data, which would
    make an outage look like an unknown ticker. When `parse_quotes` finds no `adjclose` series
    in Yahoo's response it copies `Close` into `Adj Close`, so the observation notes whether
    Yahoo really sent adjusted closes. yfinance also memoizes past-range responses in memory;
    that memo is cleared so every fetch is a fresh request and never an older response.
    """
    with _YFINANCE_STATE_LOCK:
        debug = yf.config.debug
        original_hide = debug.hide_exceptions
        original_parse = yf_utils.parse_quotes

        def observing_parse(data: Any) -> pd.DataFrame:
            if observation is not None:
                series = (data.get("indicators") or {}).get("adjclose")
                observation.adjusted_close_reported = bool(
                    series and isinstance(series[0].get("adjclose"), list)
                )
            return original_parse(data)

        YfData.cache_get.cache_clear()
        debug.hide_exceptions = False
        yf_utils.parse_quotes = observing_parse
        try:
            yield
        finally:
            debug.hide_exceptions = original_hide
            yf_utils.parse_quotes = original_parse


def _map_error(ticker: str, error: Exception) -> Exception:
    if isinstance(error, MarketDataError):
        return error
    if isinstance(error, yf_exceptions.YFRateLimitError):
        return RateLimited(f"Yahoo Finance rate-limited the request for {ticker}")
    if isinstance(error, yf_exceptions.YFTickerMissingError):
        return UnknownTicker(f"Yahoo Finance has no price data for {ticker}")
    if getattr(getattr(error, "response", None), "status_code", None) == 404:
        return UnknownTicker(f"Yahoo Finance does not know {ticker}")
    return ProviderUnavailable(f"Yahoo Finance request for {ticker} failed: {error}")


class YFinanceProvider:
    """A `MarketDataProvider` backed by yfinance, with `get_info` for listing metadata."""

    def __init__(self, ticker_factory: Callable[[str], YahooTicker] | None = None) -> None:
        self._ticker_factory = ticker_factory or yf.Ticker

    def get_series(self, ticker: str, start: date, end: date) -> PriceSeries:
        _check_ticker(ticker)
        if start > end:
            raise ValueError(f"start {start} is after end {end}")

        observation = _Observation()
        try:
            with _strict_yfinance(observation):
                raw = self._ticker_factory(ticker).history(
                    start=start.isoformat(),
                    end=(end + timedelta(days=1)).isoformat(),  # yfinance's end is exclusive
                    interval="1d",
                    auto_adjust=False,
                    actions=False,
                )
        except Exception as error:
            raise _map_error(ticker, error) from error

        if observation.adjusted_close_reported is False:
            raise ProviderUnavailable(
                f"Yahoo Finance did not report adjusted closes for {ticker}, so they are not used"
            )

        frame = self._to_price_frame(ticker, raw, start, end)
        try:
            return PriceSeries(ticker=ticker, source=YFINANCE_SOURCE, data=frame)
        except ValueError as error:
            raise ProviderUnavailable(
                f"Yahoo Finance returned unusable prices for {ticker}: {error}"
            ) from error

    def get_info(self, ticker: str) -> SecurityInfo:
        """Listing metadata for `ticker`. Fields Yahoo did not report are `None`."""
        _check_ticker(ticker)
        try:
            with _strict_yfinance():
                info = self._ticker_factory(ticker).get_info()
        except Exception as error:
            raise _map_error(ticker, error) from error

        if not isinstance(info, dict):
            raise ProviderUnavailable(f"Yahoo Finance returned unusable info for {ticker}")
        if not any(_text(info.get(key)) for key in _IDENTITY_KEYS):
            raise UnknownTicker(f"Yahoo Finance has no listing information for {ticker}")

        return SecurityInfo(
            ticker=ticker,
            name=_text(info.get("longName")) or _text(info.get("shortName")),
            quote_type=_text(info.get("quoteType"), upper=True),
            currency=_text(info.get("currency"), upper=True),
            exchange=_text(info.get("exchange"), upper=True),
            exchange_name=_text(info.get("fullExchangeName")),
        )

    @staticmethod
    def _to_price_frame(ticker: str, raw: object, start: date, end: date) -> pd.DataFrame:
        if not isinstance(raw, pd.DataFrame) or raw.empty:
            raise UnknownTicker(
                f"Yahoo Finance returned no prices for {ticker} between {start} and {end}"
            )
        if not set(_YAHOO_COLUMNS) <= set(raw.columns):
            raise ProviderUnavailable(
                f"Yahoo Finance response for {ticker} lacks the {sorted(_YAHOO_COLUMNS)} columns"
            )

        frame = raw[list(_YAHOO_COLUMNS)].rename(columns=_YAHOO_COLUMNS)
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ProviderUnavailable(f"Yahoo Finance response for {ticker} has no date index")
        if frame.index.tz is not None:
            # The index is exchange-local midnight, so dropping the zone keeps the session date.
            frame = frame.set_axis(frame.index.tz_localize(None))

        # A bar missing either price is left out, which leaves a gap rather than a made-up price.
        frame = frame.dropna(subset=PRICE_COLUMNS)
        in_range = (frame.index >= pd.Timestamp(start)) & (frame.index <= pd.Timestamp(end))
        frame = frame[in_range]
        if frame.empty:
            raise UnknownTicker(
                f"Yahoo Finance returned no complete prices for {ticker} between {start} and {end}"
            )
        return frame
