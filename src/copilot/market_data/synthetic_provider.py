"""Seeded synthetic prices for a fixed universe of fictional `.DEMO` tickers.

Everything here is generated, never fetched. It backs the public demo and the tests, so each
ticker has known volatility and correlation parameters. Series carry the source label
`SYNTHETIC_SOURCE` and must never be presented as real market prices.

Returns come from a one-factor model: `r_i = loading_i * M + sqrt(1 - loading_i^2) * E_i`
with independent standard normals `M` (market) and `E_i`. The implied correlation between
two tickers is `loading_i * loading_j`, which is always a valid correlation matrix.
"""

from dataclasses import dataclass
from datetime import date
from functools import cached_property

import numpy as np
import pandas as pd

from copilot.market_data.calendar import CALENDAR_NAME, consecutive_sessions
from copilot.market_data.provider import PriceSeries

SYNTHETIC_SOURCE = "Synthetic demo data (not real market prices)"
TRADING_DAYS_PER_YEAR = 252
DEFAULT_SEED = 19

# Every provider generates this fixed range once and slices requests from it, so a ticker's
# price on a date never depends on the requested window..
REFERENCE_START = date(2010, 1, 4)
REFERENCE_END = date(2027, 6, 30)


class UnsupportedTickerError(ValueError):
    """The ticker is not part of the synthetic demo universe."""


@dataclass(frozen=True)
class SyntheticTicker:
    ticker: str
    description: str
    annual_vol: float
    annual_drift: float  # expected arithmetic annual return
    market_loading: float  # correlation with the common market factor, in (-1, 1)
    start_price: float


UNIVERSE: tuple[SyntheticTicker, ...] = (
    SyntheticTicker("EVCO.DEMO", "Fictional electric-vehicle maker", 0.55, 0.12, 0.60, 40.0),
    SyntheticTicker("IDX.DEMO", "Fictional broad market index fund", 0.16, 0.08, 0.95, 100.0),
    SyntheticTicker("BANK.DEMO", "Fictional regional bank", 0.28, 0.07, 0.70, 55.0),
    SyntheticTicker("SOFT.DEMO", "Fictional software company", 0.30, 0.11, 0.80, 120.0),
    SyntheticTicker("UTIL.DEMO", "Fictional electric utility", 0.15, 0.05, 0.35, 70.0),
    SyntheticTicker("ENRG.DEMO", "Fictional oil and gas producer", 0.32, 0.06, 0.45, 60.0),
    SyntheticTicker("BOND.DEMO", "Fictional government bond fund", 0.07, 0.03, -0.15, 90.0),
    SyntheticTicker("GOLD.DEMO", "Fictional gold fund", 0.17, 0.04, 0.05, 80.0),
)

SUPPORTED_TICKERS: tuple[str, ...] = tuple(t.ticker for t in UNIVERSE)
_BY_TICKER = {t.ticker: t for t in UNIVERSE}


def target_correlation(ticker_a: str, ticker_b: str) -> float:
    """The correlation of daily returns the generator is built to produce."""
    a, b = _spec(ticker_a), _spec(ticker_b)
    if a.ticker == b.ticker:
        return 1.0
    return a.market_loading * b.market_loading


@dataclass(frozen=True)
class SamplePortfolio:
    label: str
    positions: tuple[tuple[str, str], ...]  # (ticker, shares as text)


CONCENTRATED_SAMPLE = SamplePortfolio(
    label="Fictional concentrated sample (heavy in EVCO.DEMO); synthetic demo data.",
    positions=(
        ("EVCO.DEMO", "200"),
        ("IDX.DEMO", "30"),
        ("BANK.DEMO", "20"),
        ("SOFT.DEMO", "10"),
        ("BOND.DEMO", "15"),
    ),
)

BALANCED_SAMPLE = SamplePortfolio(
    label="Fictional balanced sample across the demo universe; synthetic demo data.",
    positions=(
        ("EVCO.DEMO", "50"),
        ("IDX.DEMO", "60"),
        ("BANK.DEMO", "40"),
        ("SOFT.DEMO", "30"),
        ("UTIL.DEMO", "40"),
        ("ENRG.DEMO", "30"),
        ("BOND.DEMO", "60"),
        ("GOLD.DEMO", "30"),
    ),
)

SAMPLE_PORTFOLIOS: tuple[SamplePortfolio, ...] = (CONCENTRATED_SAMPLE, BALANCED_SAMPLE)


def _spec(ticker: str) -> SyntheticTicker:
    if not isinstance(ticker, str):
        raise UnsupportedTickerError(f"ticker must be a string, got {type(ticker).__name__}")
    key = ticker.strip().upper()
    try:
        return _BY_TICKER[key]
    except KeyError:
        raise UnsupportedTickerError(
            f"{ticker!r} is not in the synthetic demo universe. "
            f"Supported tickers: {', '.join(SUPPORTED_TICKERS)}"
        ) from None


class SyntheticProvider:
    """A `MarketDataProvider` that generates the same prices for the same seed.

    The close and adjusted close are identical because the demo has no dividends or splits.
    """

    def __init__(self, seed: int = DEFAULT_SEED) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("seed must be an int")
        self._seed = seed

    @property
    def seed(self) -> int:
        return self._seed

    @cached_property
    def _prices(self) -> pd.DataFrame:
        """Close prices for every ticker over the reference range, one column per ticker."""
        sessions = consecutive_sessions(REFERENCE_START, REFERENCE_END)
        rng = np.random.default_rng(self._seed)
        n = len(sessions)
        market = rng.standard_normal(n)
        columns = {}
        for spec in UNIVERSE:  # fixed order keeps each ticker's draws stable per seed
            idiosyncratic = rng.standard_normal(n)
            loading = spec.market_loading
            shock = loading * market + np.sqrt(1.0 - loading**2) * idiosyncratic
            daily_vol = spec.annual_vol / np.sqrt(TRADING_DAYS_PER_YEAR)
            daily_drift = (spec.annual_drift - 0.5 * spec.annual_vol**2) / TRADING_DAYS_PER_YEAR
            log_returns = daily_drift + daily_vol * shock
            log_returns[0] = 0.0  # the first bar is the starting price
            columns[spec.ticker] = spec.start_price * np.exp(np.cumsum(log_returns))
        return pd.DataFrame(columns, index=pd.DatetimeIndex(sessions))

    def get_series(self, ticker: str, start: date, end: date) -> PriceSeries:
        spec = _spec(ticker)
        if start > end:
            raise ValueError(f"start {start} is after end {end}")
        prices = self._prices
        first, last = prices.index[0].date(), prices.index[-1].date()
        if start < first or end > last:
            raise ValueError(
                f"{start}..{end} is outside the synthetic data range {first}..{last} "
                f"({CALENDAR_NAME} sessions)"
            )
        window = prices[spec.ticker].loc[pd.Timestamp(start) : pd.Timestamp(end)]
        if window.empty:
            raise ValueError(f"No {CALENDAR_NAME} sessions between {start} and {end}")
        frame = pd.DataFrame({"close": window, "adj_close": window})
        return PriceSeries(ticker=spec.ticker, source=SYNTHETIC_SOURCE, data=frame)
