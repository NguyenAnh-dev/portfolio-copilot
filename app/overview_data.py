"""Loads the Overview's valuation through `run_valuation`. UI-independent: no Streamlit import."""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import StaticPool

from copilot.domain import Holding
from copilot.engine.analysis import run_valuation
from copilot.engine.context import EngineResult
from copilot.engine.valuation import Valuation
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SyntheticProvider
from copilot.market_data.yfinance_provider import YFinanceProvider

OVERVIEW_SESSIONS = 15
LOCAL_BENCHMARK = "SPY"
DEMO_BENCHMARK = "IDX.DEMO"

DEMO_SOURCE = "Synthetic demo data"
LOCAL_SOURCE = "Data: Yahoo Finance via yfinance (unofficial, personal use)"

# Enough calendar days to hold OVERVIEW_SESSIONS sessions around weekends and holidays.
_LOOKBACK_CALENDAR_DAYS = 40


def benchmark_for_mode(app_mode: str) -> str:
    return DEMO_BENCHMARK if app_mode == "demo" else LOCAL_BENCHMARK


def source_label(app_mode: str) -> str:
    return DEMO_SOURCE if app_mode == "demo" else LOCAL_SOURCE


def build_market_service(app_mode: str, engine_factory: Callable[[], Engine]) -> MarketDataService:
    """Demo mode uses synthetic prices and a private in-memory cache, so it never reaches Yahoo
    or the local database. Local mode uses Yahoo through the cache on the local engine."""
    if app_mode == "demo":
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        return MarketDataService(SyntheticProvider(), PriceCache(engine))
    return MarketDataService(YFinanceProvider(), PriceCache(engine_factory()))


def load_valuation(
    holdings: Sequence[Holding], app_mode: str, service: MarketDataService, now: datetime
) -> EngineResult[Valuation]:
    """Fetch the last 15 sessions of every holding and the benchmark, then `run_valuation`.

    The fetch window never widens the fallback: `run_valuation` alone decides which session is
    used, and raises `DataUnavailable` when the newest common session is 6 or more sessions old.
    """
    benchmark = benchmark_for_mode(app_mode)
    latest = latest_completed_session(now)
    recent = consecutive_sessions(latest - timedelta(days=_LOOKBACK_CALENDAR_DAYS), latest)
    start = recent[-OVERVIEW_SESSIONS]
    tickers = list(dict.fromkeys([h.ticker for h in holdings] + [benchmark]))
    series = service.get_series(tickers, start, latest)
    return run_valuation(holdings, series, benchmark=benchmark, now=now)
