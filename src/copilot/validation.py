"""Ticker eligibility checks for adding a holding. UI-independent: no Streamlit import.

Local mode needs a US-listed, USD-denominated EQUITY or ETF, judged only from the provider's
reported `quote_type`, `currency` and `exchange`. Demo mode needs a ticker on the supported
demo list. A check returns a rejection message, or `None` when the ticker is eligible.
"""

from collections.abc import Sequence
from typing import Protocol

from copilot.market_data.provider import (
    MarketDataError,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)
from copilot.market_data.service import STALE_CACHE, VersionedInfo
from copilot.market_data.synthetic_provider import SUPPORTED_TICKERS

ALLOWED_QUOTE_TYPES = frozenset({"EQUITY", "ETF"})
ALLOWED_CURRENCY = "USD"
# Yahoo exchange codes: Nasdaq (NMS, NGM, NCM), NYSE (NYQ), NYSE American (ASE),
# NYSE Arca (PCX) and Cboe BZX (BTS).
ALLOWED_EXCHANGES = frozenset({"NMS", "NYQ", "ASE", "PCX", "BTS", "NGM", "NCM"})

UNSUPPORTED_LISTING = "Cannot confirm a supported US listing."


class VerificationUnavailable(str):
    """A rejection message that says the ticker could not be verified right now (an outage, a rate
    limit or stale metadata), not that it is ineligible. It is still the plain message text, so
    callers that only show it are unaffected; the tool layer reads the type to report the outage
    as a data problem and not as an unknown ticker."""


class InfoSource(Protocol):
    def get_info(self, ticker: str) -> VersionedInfo: ...


class TickerValidator(Protocol):
    def check(self, ticker: str) -> str | None:
        """A message saying why `ticker` is not eligible, or `None` if it is."""
        ...


def _info_rejection(info: SecurityInfo) -> str | None:
    ticker = info.ticker
    if info.quote_type is None:
        return f"Cannot confirm the security type of {ticker}; only stocks and ETFs are supported."
    if info.quote_type not in ALLOWED_QUOTE_TYPES:
        return (
            f"{ticker} is a {info.quote_type.title()}, not a stock or ETF; "
            "only stocks and ETFs are supported."
        )
    if info.currency is None:
        return f"Cannot confirm the listing currency of {ticker}; only USD is supported."
    if info.currency != ALLOWED_CURRENCY:
        return f"{ticker} is listed in {info.currency}; only USD listings are supported."
    if info.exchange not in ALLOWED_EXCHANGES:
        return UNSUPPORTED_LISTING
    return None


class LocalTickerValidator:
    """Checks a ticker against the provider's reported listing data (local mode)."""

    def __init__(self, source: InfoSource) -> None:
        self._source = source

    def check(self, ticker: str) -> str | None:
        try:
            versioned = self._source.get_info(ticker)
        except UnknownTicker:
            return f"{ticker} was not found by the market-data provider."
        except RateLimited:
            return VerificationUnavailable(
                f"Cannot verify {ticker} right now: provider is rate limiting. Try again later."
            )
        except ProviderUnavailable:
            return VerificationUnavailable(
                f"Cannot verify {ticker} right now: provider is unavailable. Try again later."
            )
        except MarketDataError as exc:
            return VerificationUnavailable(f"Cannot verify {ticker} right now ({exc}).")
        if any(w.code == STALE_CACHE for w in versioned.warnings):
            # The service served expired metadata because a refresh failed. Eligibility is only
            # ever judged from details that were just confirmed, so this is a retry, not a pass.
            return VerificationUnavailable(
                f"Cannot verify {ticker} right now: the provider could not refresh its listing "
                "details. Try again later."
            )
        return _info_rejection(versioned.info)


class DemoTickerValidator:
    """Accepts only tickers on the supported demo list (demo mode)."""

    def __init__(self, supported: Sequence[str] = SUPPORTED_TICKERS) -> None:
        self._supported = tuple(supported)

    def check(self, ticker: str) -> str | None:
        if ticker in self._supported:
            return None
        return f"Not available in the demo dataset. Supported tickers: {', '.join(self._supported)}"
