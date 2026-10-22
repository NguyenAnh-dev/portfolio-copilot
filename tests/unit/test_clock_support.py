"""The frozen app clock: every market-data "now" the app reads is FROZEN_NOW during a test."""

from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from clock_support import CLOCK_MODULES, FROZEN_NOW, freeze_app_clock
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

import overview_data
from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import latest_completed_session
from copilot.market_data.service import MarketDataService
from copilot.market_data.synthetic_provider import SYNTHETIC_SOURCE, SyntheticProvider
from sample_portfolios import replace_with_sample

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


def test_frozen_now_is_timezone_aware_and_after_the_close():
    assert FROZEN_NOW.tzinfo is not None
    assert latest_completed_session(FROZEN_NOW) == date(2026, 10, 20)


def test_every_patched_module_reads_the_frozen_instant(frozen_now):
    assert frozen_now == FROZEN_NOW
    for module in CLOCK_MODULES:
        assert module.datetime.now(UTC) == FROZEN_NOW, module.__name__
        assert module.datetime.now(timezone(timedelta(hours=-4))) == FROZEN_NOW
    assert latest_completed_session() == date(2026, 10, 20)  # the calendar's default "now"


def test_a_naive_now_is_refused(frozen_now):
    with pytest.raises(AssertionError, match="naive"):
        CLOCK_MODULES[0].datetime.now()


def test_the_real_clock_is_restored_without_the_fixture():
    for module in CLOCK_MODULES:
        assert module.datetime is datetime, module.__name__


def _no_engine():
    raise AssertionError("these builders must not touch a database file")


def test_the_offline_local_builder_is_kept_and_runs_on_the_frozen_clock(frozen_now):
    built = overview_data.build_market_service("local", _no_engine)
    served = built.get_series(["SPY"], date(2026, 10, 1), date(2026, 10, 20))["SPY"]
    assert served.series.source == "offline-test"  # tests/conftest.py's offline provider
    assert served.fetched_at == FROZEN_NOW


def test_the_demo_builder_runs_on_the_frozen_clock(frozen_now):
    built = overview_data.build_market_service("demo", _no_engine)
    served = built.get_series(["IDX.DEMO"], date(2026, 10, 1), date(2026, 10, 20))["IDX.DEMO"]
    assert served.series.source == SYNTHETIC_SOURCE
    assert served.fetched_at == FROZEN_NOW


def test_the_wrapper_refuses_a_builder_with_a_live_clock(offline_local_market_service, monkeypatch):
    def live(app_mode, engine_factory):
        return MarketDataService(SyntheticProvider(), PriceCache(_memory()), clock=_real_now)

    monkeypatch.setattr(overview_data, "build_market_service", live)
    freeze_app_clock(monkeypatch)
    with pytest.raises(AssertionError, match="frozen clock"):
        overview_data.build_market_service("demo", _no_engine)


def _real_now():
    return datetime.now(UTC)  # this module's datetime is never patched


def _memory():
    return create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )


def test_the_app_fetches_and_values_at_the_frozen_instant(monkeypatch, frozen_now):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    replace_with_sample(app.session_state["holdings_store"], "demo")
    app.run()
    assert not app.exception
    captions = " ".join(c.value for c in app.tabs[1].caption)
    assert "Data version 2026-10-20 · Synthetic demo data" in captions
