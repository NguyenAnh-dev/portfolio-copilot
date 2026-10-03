import pytest
from sqlalchemy.exc import OperationalError

import copilot.db.repository as repository_module
import copilot.db.session_store as session_store_module
from copilot.db.protocol import DuplicateTickerError
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding


def new(ticker, shares="1"):
    return Holding(ticker=ticker, shares=shares)


@pytest.fixture(params=["sqlite", "session"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return HoldingsRepository(f"sqlite:///{tmp_path / 'holdings.sqlite'}")
    return SessionHoldingsStore()


@pytest.fixture
def seeded(store):
    store.add_holding(new("TSLA", "10"))
    store.add_holding(new("AAPL", "2.5"))
    return store


def snapshot(store):
    """Every stored field, so ids and timestamps count as part of the original portfolio."""
    return [h.model_dump() for h in store.list_holdings()]


def test_replace_swaps_all_holdings_and_returns_them_sorted(seeded):
    result = seeded.replace_holdings([new("MSFT", "5"), new("AAPL", "1")])
    assert [(h.ticker, str(h.shares)) for h in result] == [("AAPL", "1"), ("MSFT", "5")]
    assert snapshot(seeded) == [h.model_dump() for h in result]
    assert all(h.id is not None and h.created_at is not None for h in result)


def test_replace_with_an_empty_list_clears_the_portfolio(seeded):
    assert seeded.replace_holdings([]) == []
    assert seeded.list_holdings() == []


def test_replace_works_on_an_empty_store(store):
    store.replace_holdings([new("MSFT")])
    assert [h.ticker for h in store.list_holdings()] == ["MSFT"]


def test_replacement_holdings_can_be_modified_and_deleted_afterwards(seeded):
    result = seeded.replace_holdings([new("MSFT")])
    seeded.update_holding(Holding(id=result[0].id, ticker="MSFT", shares="9"))
    seeded.delete_holding(result[0].id)
    assert seeded.list_holdings() == []


def test_repeated_ticker_in_replacement_keeps_the_original_portfolio(seeded):
    before = snapshot(seeded)
    with pytest.raises(DuplicateTickerError):
        seeded.replace_holdings([new("MSFT"), new("msft", "2")])
    assert snapshot(seeded) == before


@pytest.mark.parametrize("bad", ["ticker", "shares"])
def test_invalid_holding_in_replacement_keeps_the_original_portfolio(seeded, bad):
    before = snapshot(seeded)
    broken = Holding.model_construct(
        ticker="1BAD" if bad == "ticker" else "MSFT",
        shares="1" if bad == "ticker" else "-3",
    )
    with pytest.raises(ValueError):
        seeded.replace_holdings([new("GOOG"), broken])
    assert snapshot(seeded) == before


def test_sqlite_failure_after_the_old_rows_are_deleted_rolls_back(tmp_path, monkeypatch):
    repo = HoldingsRepository(f"sqlite:///{tmp_path / 'holdings.sqlite'}")
    repo.add_holding(new("TSLA", "10"))
    repo.add_holding(new("AAPL", "2.5"))
    before = snapshot(repo)

    calls = []
    real_insert = repository_module.insert

    def failing_insert(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the first new row is written, the second fails
            raise OperationalError("INSERT", {}, Exception("disk full"))
        return real_insert(*args, **kwargs)

    monkeypatch.setattr(repository_module, "insert", failing_insert)
    with pytest.raises(OperationalError):
        repo.replace_holdings([new("MSFT"), new("GOOG")])
    monkeypatch.undo()

    assert len(calls) == 2
    assert snapshot(repo) == before
    reopened = HoldingsRepository(f"sqlite:///{tmp_path / 'holdings.sqlite'}")
    assert snapshot(reopened) == before


def test_session_failure_while_building_the_replacement_keeps_the_original(monkeypatch):
    store = SessionHoldingsStore()
    store.add_holding(new("TSLA", "10"))
    store.add_holding(new("AAPL", "2.5"))
    before = snapshot(store)

    calls = []
    real_holding = session_store_module.Holding

    def failing_holding(**kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real_holding(**kwargs)

    monkeypatch.setattr(session_store_module, "Holding", failing_holding)
    with pytest.raises(RuntimeError):
        store.replace_holdings([new("MSFT"), new("GOOG")])
    monkeypatch.undo()

    assert snapshot(store) == before
    added = store.add_holding(new("NVDA"))  # ids still continue from the untouched counter
    assert added.id == 3
