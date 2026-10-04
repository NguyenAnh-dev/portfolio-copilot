"""Chooses the ticker validator for the app mode. UI-independent: no Streamlit import."""

from collections.abc import Callable

from sqlalchemy import Engine

from copilot.market_data.cache import PriceCache
from copilot.market_data.service import MarketDataService
from copilot.market_data.yfinance_provider import YFinanceProvider
from copilot.validation import DemoTickerValidator, LocalTickerValidator, TickerValidator


def build_ticker_validator(app_mode: str, engine_factory: Callable[[], Engine]) -> TickerValidator:
    """Demo mode checks the supported list and never reaches a provider or the local database.

    Local mode asks Yahoo through the cached market-data service on the local engine.
    """
    if app_mode == "demo":
        return DemoTickerValidator()
    return LocalTickerValidator(MarketDataService(YFinanceProvider(), PriceCache(engine_factory())))
