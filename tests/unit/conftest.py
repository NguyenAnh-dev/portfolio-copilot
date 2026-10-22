"""Fixtures for the tool-layer tests, and the frozen clock for the app tests."""

from datetime import datetime

import pytest
from clock_support import freeze_app_clock
from tools_support import make_service

from copilot.domain import Holding
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider


@pytest.fixture
def frozen_now(offline_local_market_service, monkeypatch) -> datetime:
    """Freeze every market-data clock lookup of the app at `clock_support.FROZEN_NOW`, wrapping
    the offline builder installed by `offline_local_market_service` (requested first)."""
    return freeze_app_clock(monkeypatch)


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
