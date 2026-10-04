from datetime import UTC, datetime

import pytest

from copilot.market_data.provider import (
    MarketDataError,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)
from copilot.market_data.service import VersionedInfo
from copilot.market_data.synthetic_provider import SUPPORTED_TICKERS
from copilot.validation import (
    ALLOWED_EXCHANGES,
    UNSUPPORTED_LISTING,
    DemoTickerValidator,
    LocalTickerValidator,
)

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def _info(ticker="ZZZA", quote_type="EQUITY", currency="USD", exchange="NMS", name="Synthetic Co"):
    return SecurityInfo(
        ticker=ticker,
        name=name,
        quote_type=quote_type,
        currency=currency,
        exchange=exchange,
        exchange_name=None,
    )


class FakeSource:
    """Stands in for MarketDataService; every value is synthetic."""

    def __init__(self, info=None, error=None):
        self._info, self._error = info, error
        self.requested = []

    def get_info(self, ticker):
        self.requested.append(ticker)
        if self._error is not None:
            raise self._error
        return VersionedInfo(self._info, NOW)


def _check(ticker="ZZZA", **fields):
    return LocalTickerValidator(FakeSource(_info(ticker, **fields))).check(ticker)


# --- local mode: accepted ----------------------------------------------------------------------


def test_the_allowed_exchange_codes_are_exactly_the_agreed_set():
    assert ALLOWED_EXCHANGES == {"NMS", "NYQ", "ASE", "PCX", "BTS", "NGM", "NCM"}


@pytest.mark.parametrize("exchange", sorted(ALLOWED_EXCHANGES))
@pytest.mark.parametrize("quote_type", ["EQUITY", "ETF"])
def test_a_usd_equity_or_etf_on_every_allowed_exchange_is_accepted(exchange, quote_type):
    assert _check(quote_type=quote_type, exchange=exchange) is None


# --- local mode: rejected ----------------------------------------------------------------------


def test_a_usd_equity_on_a_foreign_exchange_is_rejected():
    assert _check(quote_type="EQUITY", currency="USD", exchange="LSE") == UNSUPPORTED_LISTING


@pytest.mark.parametrize("exchange", ["LSE", "TOR", "GER", "PNK", "nms", "NMS ", "", "OTHER_OTC"])
def test_unrecognized_exchange_codes_are_rejected(exchange):
    assert _check(exchange=exchange) == UNSUPPORTED_LISTING


def test_a_missing_exchange_is_rejected_even_when_everything_else_looks_us():
    assert _check(exchange=None) == UNSUPPORTED_LISTING


def test_the_listing_message_is_the_required_wording():
    assert UNSUPPORTED_LISTING == "Cannot confirm a supported US listing."


def test_eligibility_is_not_inferred_from_ticker_suffix_or_name():
    # Looks American in every way except the reported exchange.
    message = _check(ticker="NYSE", name="New York Stock Exchange Inc, Delaware", exchange=None)
    assert message == UNSUPPORTED_LISTING
    assert _check(ticker="ZZZB.TO", exchange="TOR") == UNSUPPORTED_LISTING


def test_a_mutual_fund_is_rejected_with_its_type_in_the_message():
    message = _check(ticker="ZZZMX", quote_type="MUTUALFUND")
    assert message is not None
    assert "ZZZMX" in message and "Mutualfund" in message and "stocks and ETFs" in message


@pytest.mark.parametrize("quote_type", ["INDEX", "CRYPTOCURRENCY", "FUTURE", "CURRENCY", "OPTION"])
def test_other_security_types_are_rejected(quote_type):
    assert _check(quote_type=quote_type) is not None


def test_a_missing_security_type_is_rejected():
    message = _check(quote_type=None)
    assert message is not None and "Cannot confirm the security type" in message


def test_a_non_usd_listing_is_rejected_with_its_currency_in_the_message():
    message = _check(ticker="ZZZC", currency="EUR")
    assert message is not None and "ZZZC" in message and "EUR" in message and "USD" in message


def test_a_missing_currency_is_rejected():
    message = _check(currency=None)
    assert message is not None and "Cannot confirm the listing currency" in message


def test_currency_is_not_inferred_from_a_us_exchange():
    assert _check(currency="CAD", exchange="NYQ") is not None


# --- local mode: provider errors ---------------------------------------------------------------


def test_an_unknown_ticker_is_rejected_with_a_clear_message():
    validator = LocalTickerValidator(FakeSource(error=UnknownTicker("no data")))
    message = validator.check("XXXXQ")
    assert message is not None and "XXXXQ" in message and "not found" in message


@pytest.mark.parametrize(
    ("error", "fragment"),
    [
        (RateLimited("429"), "rate limiting"),
        (ProviderUnavailable("down"), "unavailable"),
        (MarketDataError("odd"), "odd"),
    ],
)
def test_a_provider_failure_never_accepts_the_ticker(error, fragment):
    message = LocalTickerValidator(FakeSource(error=error)).check("ZZZA")
    assert message is not None and "Cannot verify ZZZA" in message and fragment in message


def test_the_validator_asks_the_source_about_the_ticker_it_was_given():
    source = FakeSource(_info("ZZZA"))
    LocalTickerValidator(source).check("ZZZA")
    assert source.requested == ["ZZZA"]


# --- demo mode ---------------------------------------------------------------------------------


@pytest.mark.parametrize("ticker", SUPPORTED_TICKERS)
def test_every_supported_demo_ticker_is_accepted(ticker):
    assert DemoTickerValidator().check(ticker) is None


@pytest.mark.parametrize("ticker", ["AAPL", "TSLA", "EVCO", "EVCO.DEMO.X"])
def test_an_unsupported_ticker_gets_the_demo_message_listing_supported_tickers(ticker):
    message = DemoTickerValidator().check(ticker)
    assert message is not None
    assert message.startswith("Not available in the demo dataset. Supported tickers: ")
    assert all(t in message for t in SUPPORTED_TICKERS)


# --- expired cached metadata served by the real service after a failed refresh -----------------


class _StaleInfoProvider:
    """Synthetic provider: reports an eligible listing until `error` is set."""

    def __init__(self):
        self.error = None

    def get_info(self, ticker):
        if self.error is not None:
            raise self.error
        return _info(ticker)


@pytest.fixture
def real_service_with_expired_info(tmp_path):
    from datetime import timedelta

    from copilot.market_data.cache import PriceCache
    from copilot.market_data.service import MarketDataService

    now = [NOW]
    provider = _StaleInfoProvider()
    cache = PriceCache(f"sqlite:///{tmp_path / 'cache.sqlite'}")
    service = MarketDataService(provider, cache, clock=lambda: now[0])
    assert service.get_info("ZZZA").warnings == ()  # cache a fresh, eligible listing
    now[0] = NOW + timedelta(days=1)  # now past the 12-hour age limit
    return service, provider


@pytest.mark.parametrize("error", [RateLimited("429"), ProviderUnavailable("down")])
def test_expired_cached_metadata_after_a_failed_refresh_is_not_accepted(
    real_service_with_expired_info, error
):
    service, provider = real_service_with_expired_info
    provider.error = error
    served = service.get_info("ZZZA")
    assert [w.code for w in served.warnings] == ["STALE_CACHE"]  # service fallback is unchanged
    assert _info_rejection_free(served.info)  # the cached listing itself looked eligible

    message = LocalTickerValidator(service).check("ZZZA")
    assert message is not None
    assert "Cannot verify ZZZA" in message and "Try again later" in message


def test_the_same_cached_metadata_is_accepted_once_a_refresh_succeeds(
    real_service_with_expired_info,
):
    service, _ = real_service_with_expired_info
    assert LocalTickerValidator(service).check("ZZZA") is None


def test_fresh_cached_metadata_is_accepted_without_a_refresh(tmp_path):
    from copilot.market_data.cache import PriceCache
    from copilot.market_data.service import MarketDataService

    provider = _StaleInfoProvider()
    service = MarketDataService(
        provider, PriceCache(f"sqlite:///{tmp_path / 'c.sqlite'}"), clock=lambda: NOW
    )
    service.get_info("ZZZA")
    provider.error = ProviderUnavailable("down")  # unused: the cached copy is still fresh
    assert LocalTickerValidator(service).check("ZZZA") is None


def _info_rejection_free(info):
    from copilot.validation import _info_rejection

    return _info_rejection(info) is None
