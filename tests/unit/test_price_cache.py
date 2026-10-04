from datetime import UTC, date, datetime

import pandas as pd
import pytest
from sqlalchemy import create_engine, func, insert, inspect, select
from sqlalchemy.exc import IntegrityError

import copilot.market_data.cache as cache_module
from copilot.db.repository import HoldingsRepository
from copilot.db.schema import current_price_fetch, price_bars, price_series
from copilot.domain import Holding
from copilot.market_data.cache import PriceCache, UnsupportedEngineError
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries, SecurityInfo

T0 = datetime(2024, 3, 1, 12, 0, tzinfo=UTC)
T1 = datetime(2024, 3, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'cache.sqlite'}"


@pytest.fixture
def cache(db_url):
    return PriceCache(db_url)


def make_series(ticker, start, end, level, source="fake"):
    """Synthetic bars on every XNYS session; adj_close differs from close so both round-trip."""
    sessions = consecutive_sessions(start, end)
    closes = [level + i * 0.25 for i in range(len(sessions))]
    frame = pd.DataFrame(
        {"close": closes, "adj_close": [c * 0.9 for c in closes]},
        index=pd.DatetimeIndex(sessions),
    )
    return PriceSeries(ticker=ticker, source=source, data=frame)


def count(db_url, table, **where):
    engine = create_engine(db_url)
    with engine.connect() as conn:
        query = select(func.count()).select_from(table)
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        return conn.execute(query).scalar_one()


def test_empty_cache_has_no_current_fetch(cache):
    assert cache.load_current("FAKE") is None
    assert cache.load_info("FAKE") is None


def test_store_round_trips_bars_and_version_metadata(cache):
    series = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0 / 3)
    stored = cache.store(series, date(2024, 1, 1), date(2024, 1, 31), T0)

    loaded = cache.load_current("FAKE")
    assert loaded.fetch_id == stored.fetch_id
    assert loaded.fetched_at == T0
    assert loaded.requested_start == date(2024, 1, 1)
    assert loaded.requested_end == date(2024, 1, 31)
    assert loaded.series == series  # exact float equality, same source and dates


def test_refresh_replaces_the_whole_current_series(cache):
    old = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    # The new fetch has a shorter history and different (re-adjusted) prices.
    new = make_series("FAKE", date(2024, 1, 10), date(2024, 1, 31), 200.0)
    first = cache.store(old, date(2024, 1, 1), date(2024, 1, 31), T0)
    second = cache.store(new, date(2024, 1, 1), date(2024, 1, 31), T1)

    current = cache.load_current("FAKE")
    assert current.fetch_id == second.fetch_id != first.fetch_id
    # No bar from the old fetch survives, including dates the new fetch lacks.
    assert current.series == new
    assert current.series.first_date == date(2024, 1, 10)


def test_superseded_fetch_is_retained_unchanged(cache, db_url):
    old = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    new = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 200.0)
    first = cache.store(old, date(2024, 1, 2), date(2024, 1, 31), T0)
    cache.store(new, date(2024, 1, 2), date(2024, 1, 31), T1)

    assert count(db_url, price_series, ticker="FAKE") == 2
    assert count(db_url, current_price_fetch, ticker="FAKE") == 1
    retained = cache.load_fetch("FAKE", first.fetch_id)
    assert retained.series == old
    assert retained.fetched_at == T0


def test_load_fetch_of_unknown_id_is_none(cache):
    assert cache.load_fetch("FAKE", "missing") is None


def test_failed_swap_rolls_back_and_keeps_previous_current(cache, db_url, monkeypatch):
    old = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    first = cache.store(old, date(2024, 1, 2), date(2024, 1, 31), T0)

    def fail(*args, **kwargs):
        raise RuntimeError("crash after the bars were inserted")

    monkeypatch.setattr(cache_module, "_point_current", fail)
    new = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 200.0)
    with pytest.raises(RuntimeError):
        cache.store(new, date(2024, 1, 2), date(2024, 1, 31), T1)

    current = cache.load_current("FAKE")
    assert current.fetch_id == first.fetch_id
    assert current.series == old
    # The partial fetch was rolled back: no orphan series row or bars.
    assert count(db_url, price_series, ticker="FAKE") == 1
    assert count(db_url, price_bars, ticker="FAKE") == len(old)


def test_reads_never_mix_fetches_when_dates_overlap(cache):
    # Overlapping dates with different prices: a mixed read would contain both levels.
    cache.store(
        make_series("FAKE", date(2024, 1, 2), date(2024, 1, 20), 100.0),
        date(2024, 1, 2),
        date(2024, 1, 20),
        T0,
    )
    new = make_series("FAKE", date(2024, 1, 10), date(2024, 1, 31), 500.0)
    second = cache.store(new, date(2024, 1, 2), date(2024, 1, 31), T1)

    frame = cache.load_current("FAKE").series.to_frame()
    assert (frame["close"] >= 500.0).all()
    assert cache.load_current("FAKE").fetch_id == second.fetch_id


def test_tickers_have_independent_current_fetches(cache):
    a = cache.store(
        make_series("AAA", date(2024, 1, 2), date(2024, 1, 31), 10.0),
        date(2024, 1, 2),
        date(2024, 1, 31),
        T0,
    )
    b = cache.store(
        make_series("BBB", date(2024, 1, 2), date(2024, 1, 31), 20.0),
        date(2024, 1, 2),
        date(2024, 1, 31),
        T0,
    )
    assert cache.load_current("AAA").fetch_id == a.fetch_id
    assert cache.load_current("BBB").fetch_id == b.fetch_id
    assert cache.load_fetch("AAA", b.fetch_id) is None


def test_pointer_cannot_name_another_tickers_fetch(cache, db_url):
    b = cache.store(
        make_series("BBB", date(2024, 1, 2), date(2024, 1, 31), 20.0),
        date(2024, 1, 2),
        date(2024, 1, 31),
        T0,
    )
    engine = create_engine(db_url)
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        with pytest.raises(IntegrityError):
            conn.execute(insert(current_price_fetch).values(ticker="AAA", fetch_id=b.fetch_id))


def test_store_rejects_bars_outside_the_requested_range(cache):
    series = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    with pytest.raises(ValueError, match="outside the requested range"):
        cache.store(series, date(2024, 1, 5), date(2024, 1, 31), T0)
    with pytest.raises(ValueError, match="after"):
        cache.store(series, date(2024, 2, 1), date(2024, 1, 1), T0)
    assert cache.load_current("FAKE") is None


def test_security_info_round_trips_and_is_replaced(cache):
    info = SecurityInfo("FAKE", "Fake Corp", "EQUITY", "USD", None, None)
    cache.store_info(info, T0)
    loaded = cache.load_info("FAKE")
    assert loaded.info == info
    assert loaded.fetched_at == T0

    renamed = SecurityInfo("FAKE", "Fake Holdings", "EQUITY", "USD", "NMS", "NasdaqGS")
    cache.store_info(renamed, T1)
    loaded = cache.load_info("FAKE")
    assert loaded.info == renamed
    assert loaded.fetched_at == T1


def test_cache_shares_a_database_with_holdings(db_url):
    repo = HoldingsRepository(db_url)
    repo.add_holding(Holding(ticker="FAKE", shares="1"))
    cache = PriceCache(db_url)
    cache.store(
        make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0),
        date(2024, 1, 2),
        date(2024, 1, 31),
        T0,
    )
    assert [h.ticker for h in HoldingsRepository(db_url).list_holdings()] == ["FAKE"]
    assert cache.load_current("FAKE") is not None


# --- Atomicity needs a transactional engine (review issue 3) ---

AUTOCOMMIT_ENGINES = [
    pytest.param({"isolation_level": "AUTOCOMMIT"}, id="sqlalchemy-autocommit"),
    pytest.param({"connect_args": {"autocommit": True}}, id="driver-autocommit"),
]
TRANSACTIONAL_ENGINES = [
    pytest.param({}, id="default"),
    pytest.param({"connect_args": {"autocommit": False}}, id="driver-autocommit-false"),
]


@pytest.mark.parametrize("engine_kwargs", TRANSACTIONAL_ENGINES)
def test_failure_after_the_pointer_switch_rolls_back(db_url, monkeypatch, engine_kwargs):
    cache = PriceCache(create_engine(db_url, **engine_kwargs))
    old = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    first = cache.store(old, date(2024, 1, 2), date(2024, 1, 31), T0)

    original = cache_module._point_current

    def switch_then_fail(conn, ticker, fetch_id):
        original(conn, ticker, fetch_id)
        raise RuntimeError("crash after the current pointer was switched")

    monkeypatch.setattr(cache_module, "_point_current", switch_then_fail)
    new = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 200.0)
    with pytest.raises(RuntimeError, match="pointer was switched"):
        cache.store(new, date(2024, 1, 2), date(2024, 1, 31), T1)

    current = cache.load_current("FAKE")
    assert current.fetch_id == first.fetch_id
    assert current.series == old
    assert count(db_url, price_series, ticker="FAKE") == 1
    assert count(db_url, price_bars, ticker="FAKE") == len(old)


@pytest.mark.parametrize("engine_kwargs", AUTOCOMMIT_ENGINES)
def test_autocommit_engine_is_rejected_before_any_write(db_url, engine_kwargs):
    seeded = PriceCache(db_url)
    old = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 100.0)
    first = seeded.store(old, date(2024, 1, 2), date(2024, 1, 31), T0)

    with pytest.raises(UnsupportedEngineError, match="autocommit"):
        PriceCache(create_engine(db_url, **engine_kwargs))

    assert seeded.load_current("FAKE").fetch_id == first.fetch_id
    assert count(db_url, price_series, ticker="FAKE") == 1


@pytest.mark.parametrize("engine_kwargs", AUTOCOMMIT_ENGINES)
def test_autocommit_connection_is_rejected_at_checkout(db_url, monkeypatch, engine_kwargs):
    cache = PriceCache(db_url)
    # Swap in an autocommit engine after construction, as a pool could hand one out later.
    monkeypatch.setattr(cache, "_engine", create_engine(db_url, **engine_kwargs))
    new = make_series("FAKE", date(2024, 1, 2), date(2024, 1, 31), 200.0)
    with pytest.raises(UnsupportedEngineError):
        cache.store(new, date(2024, 1, 2), date(2024, 1, 31), T1)
    assert count(db_url, price_series) == 0
    assert count(db_url, price_bars) == 0


@pytest.mark.parametrize("engine_kwargs", AUTOCOMMIT_ENGINES)
def test_rejected_engine_creates_no_tables_on_a_fresh_database(tmp_path, engine_kwargs):
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.sqlite'}", **engine_kwargs)
    with pytest.raises(UnsupportedEngineError):
        PriceCache(engine)
    assert inspect(create_engine(f"sqlite:///{tmp_path / 'fresh.sqlite'}")).get_table_names() == []
