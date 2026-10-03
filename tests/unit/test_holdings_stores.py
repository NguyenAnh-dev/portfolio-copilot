"""Behavior shared by every HoldingsStore, plus the SQLite and session specifics."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text

import copilot.db.session_store as session_store_module
from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError, HoldingsStore
from copilot.db.repository import HoldingsRepository
from copilot.db.schema import create_sqlite_engine
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.sample_portfolio import sample_holdings

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class StepClock:
    """Each call returns a time one minute after the previous call."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._now = START - timedelta(minutes=1)

    def __call__(self) -> datetime:
        self._now += timedelta(minutes=1)
        return self._now


@pytest.fixture(params=["sqlite", "session"])
def store(request, tmp_path):
    clock = StepClock()
    if request.param == "sqlite":
        engine = create_sqlite_engine(tmp_path / "holdings.db")
        repo = HoldingsRepository(engine, clock=clock)
        clock.reset()  # creating the portfolio row used the first tick
        yield repo
        engine.dispose()
    else:
        yield SessionHoldingsStore(clock=clock)


def holding(ticker: str, shares: str) -> Holding:
    return Holding(ticker=ticker, shares=shares)


def test_store_satisfies_the_protocol(store):
    assert isinstance(store, HoldingsStore)


def test_new_store_is_empty(store):
    assert store.list_holdings() == []


def test_add_returns_a_normalized_record_with_id_and_timestamps(store):
    record = store.add_holding(holding(" tsla ", "10.5"))
    assert record.ticker == "TSLA"
    assert record.shares == Decimal("10.5")
    assert record.id >= 1
    assert record.created_at == START
    assert record.updated_at == START
    assert store.list_holdings() == [record]


def test_list_is_ordered_by_ticker(store):
    for ticker in ["MSFT", "AAPL", "TSLA"]:
        store.add_holding(holding(ticker, "1"))
    assert [h.ticker for h in store.list_holdings()] == ["AAPL", "MSFT", "TSLA"]


def test_duplicate_ticker_is_rejected_and_nothing_changes(store):
    store.add_holding(holding("TSLA", "10"))
    with pytest.raises(DuplicateTickerError):
        store.add_holding(holding(" tsla", "99"))
    remaining = store.list_holdings()
    assert [(h.ticker, h.shares) for h in remaining] == [("TSLA", Decimal("10"))]


def test_update_changes_shares_and_updated_at_only(store):
    created = store.add_holding(holding("TSLA", "10"))
    updated = store.update_holding(created.id, holding("TSLA", "12.25"))
    assert updated.id == created.id
    assert updated.shares == Decimal("12.25")
    assert updated.created_at == created.created_at
    assert updated.updated_at == START + timedelta(minutes=1)
    assert store.list_holdings() == [updated]


def test_update_can_change_the_ticker(store):
    created = store.add_holding(holding("TSLA", "10"))
    updated = store.update_holding(created.id, holding("AAPL", "10"))
    assert [h.ticker for h in store.list_holdings()] == ["AAPL"]
    assert updated.id == created.id


def test_update_to_another_holdings_ticker_is_rejected(store):
    store.add_holding(holding("TSLA", "10"))
    aapl = store.add_holding(holding("AAPL", "5"))
    with pytest.raises(DuplicateTickerError):
        store.update_holding(aapl.id, holding("TSLA", "5"))
    assert {h.ticker: h.shares for h in store.list_holdings()} == {
        "TSLA": Decimal("10"),
        "AAPL": Decimal("5"),
    }


def test_update_unknown_id_is_rejected(store):
    with pytest.raises(HoldingNotFoundError):
        store.update_holding(999, holding("TSLA", "1"))


def test_delete_removes_the_holding(store):
    tsla = store.add_holding(holding("TSLA", "10"))
    store.add_holding(holding("AAPL", "5"))
    store.delete_holding(tsla.id)
    assert [h.ticker for h in store.list_holdings()] == ["AAPL"]


def test_delete_unknown_id_is_rejected(store):
    with pytest.raises(HoldingNotFoundError):
        store.delete_holding(999)


def test_deleted_ids_are_not_reused(store):
    first = store.add_holding(holding("TSLA", "1"))
    store.delete_holding(first.id)
    second = store.add_holding(holding("TSLA", "1"))
    assert second.id != first.id


def test_deleted_ticker_can_be_added_again(store):
    first = store.add_holding(holding("TSLA", "1"))
    store.delete_holding(first.id)
    store.add_holding(holding("TSLA", "2"))
    assert [(h.ticker, h.shares) for h in store.list_holdings()] == [("TSLA", Decimal("2"))]


@pytest.mark.parametrize("shares", ["0.000001", "123.456789", "0.1", "1000000"])
def test_shares_round_trip_exactly(store, shares):
    store.add_holding(holding("TSLA", shares))
    stored = store.list_holdings()[0].shares
    assert isinstance(stored, Decimal)
    assert stored == Decimal(shares)
    assert str(stored) == shares


def test_decimal_sum_stays_exact_after_round_trip(store):
    store.add_holding(holding("TSLA", "0.1"))
    store.add_holding(holding("AAPL", "0.2"))
    assert sum(h.shares for h in store.list_holdings()) == Decimal("0.3")


def test_invalid_holdings_that_bypass_validation_are_rejected(store):
    bad = Holding.model_construct(ticker="tsla", shares=Decimal("-1"))
    with pytest.raises(ValidationError):
        store.add_holding(bad)
    created = store.add_holding(holding("TSLA", "1"))
    with pytest.raises(ValidationError):
        store.update_holding(created.id, bad)
    assert store.list_holdings() == [created]


def test_sample_portfolios_load_into_a_store(store):
    for mode in ("local", "demo"):
        sample = sample_holdings(mode)
        assert len({h.ticker for h in sample}) == len(sample)
        for item in sample:
            store.add_holding(item)
        assert {h.ticker for h in store.list_holdings()} == {h.ticker for h in sample}
        for record in store.list_holdings():
            store.delete_holding(record.id)


def test_demo_sample_uses_only_fictional_demo_tickers():
    assert all(h.ticker.endswith(".DEMO") for h in sample_holdings("demo"))
    assert not any(h.ticker.endswith(".DEMO") for h in sample_holdings("local"))


# --- SQLite specifics ---------------------------------------------------------------------


def test_holdings_persist_across_a_restart(tmp_path):
    path = tmp_path / "holdings.db"
    engine = create_sqlite_engine(path)
    repo = HoldingsRepository(engine, clock=StepClock())
    saved = repo.add_holding(holding("TSLA", "123.456789"))
    engine.dispose()

    reopened_engine = create_sqlite_engine(path)
    reopened = HoldingsRepository(reopened_engine)
    assert reopened.list_holdings() == [saved]
    reopened_engine.dispose()


def test_two_repositories_share_the_same_single_portfolio(tmp_path):
    engine = create_sqlite_engine(tmp_path / "holdings.db")
    HoldingsRepository(engine)
    repo = HoldingsRepository(engine)
    repo.add_holding(holding("TSLA", "1"))
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM portfolios")).scalar_one() == 1
    engine.dispose()


def test_portfolio_row_has_name_benchmark_and_created_at(tmp_path):
    engine = create_sqlite_engine(tmp_path / "holdings.db")
    HoldingsRepository(engine, portfolio_name="Mine", benchmark_ticker="QQQ", clock=StepClock())
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT name, benchmark_ticker, created_at FROM portfolios")
        ).one()
    assert row.name == "Mine"
    assert row.benchmark_ticker == "QQQ"
    assert row.created_at == START.isoformat()
    engine.dispose()


def test_shares_are_stored_as_text_and_timestamps_as_utc_iso(tmp_path):
    engine = create_sqlite_engine(tmp_path / "holdings.db")
    plus_two = timezone(timedelta(hours=2))
    repo = HoldingsRepository(engine, clock=lambda: datetime(2026, 3, 1, 14, 0, tzinfo=plus_two))
    repo.add_holding(holding("TSLA", "0.000001"))
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT typeof(shares) AS kind, shares, created_at FROM holdings")
        ).one()
    assert row.kind == "text"
    assert row.shares == "0.000001"
    assert row.created_at == "2026-03-01T12:00:00+00:00"
    engine.dispose()


def test_foreign_keys_are_enforced(tmp_path):
    engine = create_sqlite_engine(tmp_path / "holdings.db")
    HoldingsRepository(engine)
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    engine.dispose()


def test_database_folder_is_created(tmp_path):
    engine = create_sqlite_engine(tmp_path / "nested" / "data" / "holdings.db")
    HoldingsRepository(engine)
    assert (tmp_path / "nested" / "data" / "holdings.db").exists()
    engine.dispose()


# --- Session store specifics --------------------------------------------------------------


def test_two_session_stores_do_not_share_data():
    first, second = SessionHoldingsStore(), SessionHoldingsStore()
    first.add_holding(holding("TSLA", "10"))
    assert second.list_holdings() == []
    second.add_holding(holding("TSLA", "99"))
    assert [h.shares for h in first.list_holdings()] == [Decimal("10")]
    assert [h.shares for h in second.list_holdings()] == [Decimal("99")]


def test_session_store_keeps_no_mutable_state_outside_the_instance():
    containers = (list, dict, set)
    class_level = [
        name for name, value in vars(SessionHoldingsStore).items() if isinstance(value, containers)
    ]
    module_level = [
        name
        for name, value in vars(session_store_module).items()
        if isinstance(value, containers) and not name.startswith("__")
    ]
    assert class_level == []
    assert module_level == []
