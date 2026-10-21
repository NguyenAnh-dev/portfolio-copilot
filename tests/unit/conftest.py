"""Fixtures for the tool-layer tests."""

import pytest
from tools_support import make_service

from copilot.domain import Holding
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider


@pytest.fixture
def synthetic_service() -> MarketDataService:
    return make_service(SyntheticProvider())


@pytest.fixture
def concentrated_holdings() -> list[Holding]:
    return [
        Holding(ticker="EVCO.DEMO", shares="200"),
        Holding(ticker="IDX.DEMO", shares="30"),
        Holding(ticker="BANK.DEMO", shares="20"),
        Holding(ticker="SOFT.DEMO", shares="10"),
        Holding(ticker="BOND.DEMO", shares="15"),
    ]
