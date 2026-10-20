"""Keeps the app tests offline: local mode would otherwise ask Yahoo for the Overview's prices."""

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

import overview_data
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService


class _ConstantPriceProvider:
    """Fully synthetic: every ticker closes at 10.0 on every session. Never touches a network."""

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        frame = pd.DataFrame(
            {"close": [10.0] * len(sessions), "adj_close": [10.0] * len(sessions)},
            index=pd.DatetimeIndex(sessions),
        )
        return PriceSeries(ticker=ticker, source="offline-test", data=frame)


@pytest.fixture(autouse=True)
def offline_local_market_service(monkeypatch):
    real_builder = overview_data.build_market_service

    def build(app_mode, engine_factory):
        if app_mode == "demo":
            return real_builder(app_mode, engine_factory)
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        return MarketDataService(_ConstantPriceProvider(), PriceCache(engine))

    monkeypatch.setattr(overview_data, "build_market_service", build)
