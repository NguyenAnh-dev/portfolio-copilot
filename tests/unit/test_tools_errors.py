"""Regressions: share counts that underflow, and ticker-validation outages reported as data errors.

Everything here is offline and synthetic.
"""

from datetime import timedelta

import pytest
from tools_support import (
    DEMO_BENCHMARK,
    TOOLS_NOW,
    FlatProvider,
    assert_close,
    make_registry,
    make_service,
)

from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.market_data.cache import PriceCache
from copilot.market_data.provider import (
    MarketDataError,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)
from copilot.market_data.service import MarketDataService, VersionedInfo
from copilot.validation import DemoTickerValidator, LocalTickerValidator, VerificationUnavailable

# --- share counts that underflow float64 ---
# 1e-316 dollars is a positive, representable float64 (subnormal). Divided by a 1e10 price the exact
# share count is 1e-326, which float64 rounds to 0.0. A position that exists must not be reported as
# 0 shares, so the tool refuses instead of printing a false figure.

HIGH_PRICES = {"EVCO.DEMO": 40.0, "BOND.DEMO": 20.0, "IDX.DEMO": 1e10}


def _high_price_registry(holdings, store=None):
    return make_registry(
        holdings,
        make_service(FlatProvider(HIGH_PRICES)),
        get_holdings=None if store is None else store.list_holdings,
    )


def _evco_bond():
    return [Holding(ticker="EVCO.DEMO", shares="200"), Holding(ticker="BOND.DEMO", shares="100")]


def _sell_dollars(sell, buy, dollars):
    return {"trades": [{"sell_ticker": sell, "dollars": dollars, "buy_ticker": buy}]}


def test_a_bought_share_count_that_underflows_to_zero_is_refused():
    registry = _high_price_registry(_evco_bond())

    result = registry.dispatch(
        "simulate_reallocation", _sell_dollars("EVCO.DEMO", "IDX.DEMO", "1e-316")
    )

    assert result.ok is False
    assert result.error.code == "CALCULATION_ERROR"
    assert "IDX.DEMO" in result.error.message and "too small" in result.error.message
    assert result.results == {} and result.fields == {}
    assert registry.scenarios_created == 0


def test_a_sold_share_count_that_underflows_to_zero_is_refused():
    holdings = [Holding(ticker="IDX.DEMO", shares="1"), Holding(ticker="EVCO.DEMO", shares="200")]
    registry = _high_price_registry(holdings)

    result = registry.dispatch(
        "simulate_reallocation", _sell_dollars("IDX.DEMO", "EVCO.DEMO", "1e-316")
    )

    assert result.ok is False
    assert result.error.code == "CALCULATION_ERROR"
    assert "IDX.DEMO" in result.error.message and "too small" in result.error.message
    assert registry.scenarios_created == 0


def test_a_refused_underflow_leaves_the_saved_holdings_alone():
    store = SessionHoldingsStore()
    for holding in _evco_bond():
        store.add_holding(holding)
    registry = _high_price_registry(None, store)
    before = [h.model_dump() for h in store.list_holdings()]

    registry.dispatch("simulate_reallocation", _sell_dollars("EVCO.DEMO", "IDX.DEMO", "1e-316"))

    assert [h.model_dump() for h in store.list_holdings()] == before


def test_a_small_but_representable_share_count_is_still_reported():
    registry = _high_price_registry(_evco_bond())

    result = registry.dispatch(
        "simulate_reallocation", _sell_dollars("EVCO.DEMO", "IDX.DEMO", "1e-6")
    )

    assert result.ok
    trade = result.results["trades"][0]
    # 1e-6 dollars at 40 sells 2.5e-8 shares and, at 1e10 a share, buys 1e-16 shares.
    assert_close(trade["shares_sold"], 2.5e-8, {"rel": 1e-9})
    assert_close(trade["shares_bought"], 1e-16, {"rel": 1e-9})
    assert_close(result.results["after"]["shares"]["IDX.DEMO"], 1e-16, {"rel": 1e-9})
    assert registry.scenarios_created == 1


# --- ticker-validation outages are data errors, not unknown tickers ---

PRICES = {"EVCO.DEMO": 40.0, "BOND.DEMO": 20.0, DEMO_BENCHMARK: 50.0, "ZZZA": 25.0}
BUY_ZZZA = {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "ZZZA"}]}
COMPARE_ZZZA = {"benchmark": "ZZZA", "lookback": "1y"}
CALLS = [("simulate_reallocation", BUY_ZZZA), ("compare_with_benchmark", COMPARE_ZZZA)]


def _info(ticker="ZZZA", quote_type="EQUITY", currency="USD", exchange="NMS"):
    return SecurityInfo(
        ticker=ticker,
        name="Synthetic Co",
        quote_type=quote_type,
        currency=currency,
        exchange=exchange,
        exchange_name=None,
    )


class _Source:
    """Stands in for the market-data service in the validator; every value is synthetic."""

    def __init__(self, info=None, error=None):
        self.info, self.error = info, error

    def get_info(self, ticker):
        if self.error is not None:
            raise self.error
        return VersionedInfo(self.info, TOOLS_NOW)


def _local_registry(source):
    holdings = [
        Holding(ticker="EVCO.DEMO", shares="200"),
        Holding(ticker="BOND.DEMO", shares="100"),
    ]
    return make_registry(
        holdings,
        make_service(FlatProvider(PRICES)),
        validator=LocalTickerValidator(source),
    )


@pytest.mark.parametrize(("name", "args"), CALLS)
@pytest.mark.parametrize(
    "error", [RateLimited("429"), ProviderUnavailable("down"), MarketDataError("odd")]
)
def test_a_validator_that_cannot_reach_the_provider_is_data_unavailable(name, args, error):
    registry = _local_registry(_Source(error=error))

    result = registry.dispatch(name, args)

    assert result.ok is False
    assert result.error.code == "DATA_UNAVAILABLE"
    assert "Cannot verify ZZZA right now" in result.error.message
    assert registry.scenarios_created == 0


@pytest.mark.parametrize(("name", "args"), CALLS)
def test_a_ticker_the_provider_does_not_know_is_still_unknown_ticker(name, args):
    registry = _local_registry(_Source(error=UnknownTicker("no data")))

    result = registry.dispatch(name, args)

    assert result.ok is False and result.error.code == "UNKNOWN_TICKER"
    assert "not found" in result.error.message


@pytest.mark.parametrize(("name", "args"), CALLS)
@pytest.mark.parametrize(
    ("fields", "fragment"),
    [
        ({"currency": "CAD"}, "CAD"),
        ({"quote_type": "MUTUALFUND"}, "not a stock or ETF"),
        ({"exchange": "TOR"}, "Cannot confirm a supported US listing"),
    ],
)
def test_a_known_but_ineligible_ticker_is_unknown_ticker(name, args, fields, fragment):
    registry = _local_registry(_Source(_info(**fields)))

    result = registry.dispatch(name, args)

    assert result.ok is False and result.error.code == "UNKNOWN_TICKER"
    assert fragment in result.error.message


@pytest.mark.parametrize(("name", "args"), CALLS)
def test_an_eligible_ticker_passes_the_validator_and_the_tool_runs(name, args):
    registry = _local_registry(_Source(_info()))

    result = registry.dispatch(name, args)

    assert result.ok, result.error


# Expired cached metadata served after a failed refresh, through the real service: the validator
# calls this a retry, so the tool reports an outage; once a refresh works the ticker is accepted.


class _InfoProvider:
    def __init__(self):
        self.error = None

    def get_info(self, ticker):
        if self.error is not None:
            raise self.error
        return _info(ticker)


@pytest.mark.parametrize("error", [RateLimited("429"), ProviderUnavailable("down")])
def test_expired_cached_listing_metadata_is_data_unavailable_until_a_refresh_works(error):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    clock = [TOOLS_NOW]
    provider = _InfoProvider()
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    info_service = MarketDataService(provider, PriceCache(engine), clock=lambda: clock[0])
    assert info_service.get_info("ZZZA").warnings == ()  # cache a fresh, eligible listing
    clock[0] = TOOLS_NOW + timedelta(days=1)  # past the 12-hour age limit
    provider.error = error
    registry = _local_registry(info_service)

    stale = registry.dispatch("simulate_reallocation", BUY_ZZZA)

    assert stale.ok is False and stale.error.code == "DATA_UNAVAILABLE"
    assert "could not refresh" in stale.error.message
    assert registry.scenarios_created == 0

    provider.error = None
    fresh = registry.dispatch("simulate_reallocation", BUY_ZZZA)

    assert fresh.ok, fresh.error
    assert registry.scenarios_created == 1


# The outage marker is only a type: the message text is unchanged for every other caller.


def test_an_outage_message_is_a_marked_str_and_a_rejection_is_a_plain_str():
    outage = LocalTickerValidator(_Source(error=RateLimited("429"))).check("ZZZA")
    unknown = LocalTickerValidator(_Source(error=UnknownTicker("none"))).check("ZZZA")
    ineligible = LocalTickerValidator(_Source(_info(currency="CAD"))).check("ZZZA")
    demo = DemoTickerValidator().check("AAPL")

    assert isinstance(outage, VerificationUnavailable) and isinstance(outage, str)
    assert outage.startswith("Cannot verify ZZZA right now")
    for rejection in (unknown, ineligible, demo):
        assert isinstance(rejection, str) and not isinstance(rejection, VerificationUnavailable)
    assert LocalTickerValidator(_Source(_info())).check("ZZZA") is None


def test_a_demo_rejection_stays_an_unknown_ticker_through_the_tool():
    registry = make_registry(
        [Holding(ticker="EVCO.DEMO", shares="200")],
        make_service(FlatProvider(PRICES)),
        validator=DemoTickerValidator(),
    )

    result = registry.dispatch("simulate_reallocation", BUY_ZZZA)

    assert result.ok is False and result.error.code == "UNKNOWN_TICKER"
    assert "demo dataset" in result.error.message
