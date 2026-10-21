"""Shared helpers for the tool-layer tests: fully synthetic prices, no network."""

from datetime import UTC, datetime

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import MarketDataService
from copilot.tools import ToolDeps, ToolRegistry
from copilot.validation import DemoTickerValidator

TOOLS_NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)
DEMO_BENCHMARK = "IDX.DEMO"


def make_service(provider) -> MarketDataService:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    return MarketDataService(provider, PriceCache(engine), clock=lambda: TOOLS_NOW)


def make_registry(
    holdings, service, *, validator=None, benchmark=DEMO_BENCHMARK, get_holdings=None
) -> ToolRegistry:
    return ToolRegistry(
        ToolDeps(
            get_holdings=get_holdings or (lambda: holdings),
            service=service,
            validator=validator or DemoTickerValidator(),
            benchmark=benchmark,
            clock=lambda: TOOLS_NOW,
        )
    )


class FlatProvider:
    """Each ticker closes at one fixed price on every session."""

    def __init__(self, prices: dict[str, float]) -> None:
        self.prices = prices

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)
        closes = [self.prices[ticker]] * len(sessions)
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="fake", data=frame)


# PLAN section 6, rule 8: identities rel=1e-9 with abs=1e-12, hand-computed examples abs=1e-6, and
# no floating-point test asserts exact equality.
IDENTITY = {"rel": 1e-9, "abs": 1e-12}
HAND = {"abs": 1e-6}


def assert_close(actual, expected, tol=IDENTITY, where="result"):
    """Compare nested results: numbers within `tol`; text, None and booleans exactly."""
    import pytest

    if isinstance(expected, dict):
        assert isinstance(actual, dict), where
        assert set(actual) == set(expected), where
        for key in expected:
            assert_close(actual[key], expected[key], tol, f"{where}.{key}")
    elif isinstance(expected, list | tuple):
        assert isinstance(actual, list | tuple), where
        assert len(actual) == len(expected), where
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            assert_close(a, e, tol, f"{where}[{i}]")
    elif expected is None or isinstance(expected, bool | str):
        assert actual is expected or actual == expected, where
        assert type(actual) is type(expected), where
    else:
        assert actual == pytest.approx(expected, **tol), where
