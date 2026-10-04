"""The market-data provider interface and the validated daily price series type."""

from dataclasses import InitVar, dataclass, field
from datetime import date
from typing import Protocol, runtime_checkable

import numpy as np
import pandas as pd

from copilot.market_data.calendar import consecutive_sessions

PRICE_COLUMNS = ["close", "adj_close"]


def _validated_copy(data: pd.DataFrame) -> pd.DataFrame:
    """Validate daily bars and return a private copy. Never fills or alters the prices."""
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data must be a pandas DataFrame")
    if set(data.columns) != set(PRICE_COLUMNS) or len(data.columns) != len(PRICE_COLUMNS):
        raise ValueError(f"data must have exactly the columns {PRICE_COLUMNS}")
    if data.empty:
        raise ValueError("data must contain at least one bar")

    index = data.index
    if not isinstance(index, pd.DatetimeIndex):
        raise ValueError("index must be a DatetimeIndex of session dates")
    if index.tz is not None:
        raise ValueError("index must be timezone-naive session dates")
    if not (index == index.normalize()).all():
        raise ValueError("index must contain dates without a time of day")
    if not index.is_unique:
        raise ValueError("index contains duplicate session dates")
    if not index.is_monotonic_increasing:
        raise ValueError("index must be sorted in increasing date order")

    for column in PRICE_COLUMNS:
        dtype = data[column].dtype
        if pd.api.types.is_complex_dtype(dtype):
            raise ValueError(f"{column} must be real numbers, not complex")
        if not pd.api.types.is_numeric_dtype(dtype) or pd.api.types.is_bool_dtype(dtype):
            raise ValueError(f"{column} must be numeric")
    frame = data[PRICE_COLUMNS].astype("float64")
    if not np.isfinite(frame.to_numpy()).all():
        raise ValueError("prices must be finite; missing prices are never filled")
    if not (frame > 0).to_numpy().all():
        raise ValueError("prices must be positive")

    # Missing sessions are allowed and kept as gaps, but a bar must be on a real XNYS session.
    sessions = pd.DatetimeIndex(consecutive_sessions(index[0].date(), index[-1].date()))
    off_session = index[~index.isin(sessions)]
    if len(off_session) > 0:
        raise ValueError(f"index contains non-session dates: {[d.date() for d in off_session]}")

    return _isolated_copy(frame)


def _isolated_copy(frame: pd.DataFrame) -> pd.DataFrame:
    """Copy a frame so that it shares no memory with the original, index included.

    `DataFrame.copy(deep=True)` still shares the index's underlying buffer, so the values,
    the index, and the column labels are each rebuilt from copied arrays.
    """
    return pd.DataFrame(
        {column: frame[column].to_numpy(dtype="float64", copy=True) for column in PRICE_COLUMNS},
        index=pd.DatetimeIndex(frame.index.to_numpy(copy=True)),
    )


@dataclass(frozen=True, eq=False)
class PriceSeries:
    """Daily raw and adjusted closes for one ticker, indexed by XNYS session date.

    The frame is validated and copied on construction, and every read returns a fresh copy,
    so callers cannot change a series after it is built.
    """

    ticker: str
    source: str
    data: InitVar[pd.DataFrame]
    _frame: pd.DataFrame = field(init=False, repr=False)

    def __post_init__(self, data: pd.DataFrame) -> None:
        if not isinstance(self.ticker, str) or not self.ticker.strip():
            raise ValueError("ticker must be a non-empty string")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source must be a non-empty string")
        object.__setattr__(self, "_frame", _validated_copy(data))

    def to_frame(self) -> pd.DataFrame:
        """A copy of the bars with columns `close` and `adj_close`."""
        return _isolated_copy(self._frame)

    @property
    def first_date(self) -> date:
        return self._frame.index[0].date()

    @property
    def last_date(self) -> date:
        return self._frame.index[-1].date()

    def __len__(self) -> int:
        return len(self._frame)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PriceSeries):
            return NotImplemented
        return (
            self.ticker == other.ticker
            and self.source == other.source
            and self._frame.equals(other._frame)
        )


class MarketDataError(Exception):
    """Base class for failures reported by a market-data provider."""


class UnknownTicker(MarketDataError):
    """The provider has no data for the ticker."""


class RateLimited(MarketDataError):
    """The provider refused the request because of rate limiting. Retrying later may work."""


class ProviderUnavailable(MarketDataError):
    """The provider failed, was unreachable, or returned a response that could not be used."""


@dataclass(frozen=True)
class SecurityInfo:
    """Listing metadata for one security, exactly as the provider reported it.

    A field the provider did not report is `None`. Nothing is assumed or defaulted, so a
    missing currency, exchange, or quote type stays visible to whoever checks eligibility.
    """

    ticker: str
    name: str | None
    quote_type: str | None
    currency: str | None
    exchange: str | None
    exchange_name: str | None


@runtime_checkable
class MarketDataProvider(Protocol):
    """A source of daily price history for one ticker.

    Implementations return only prices the source reported. They must not estimate or
    substitute missing sessions or tickers, and they raise a clear error instead.
    """

    def get_series(self, ticker: str, start: date, end: date) -> PriceSeries:
        """Raw and adjusted closes for `ticker` over `start` to `end`, from a single fetch."""
        ...
