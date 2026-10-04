import subprocess
import sys
from datetime import UTC, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

import copilot.db.session_store as session_store_module
from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError, HoldingsStorage
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding


def new(ticker="TSLA", shares="10"):
    return Holding(ticker=ticker, shares=shares)


@pytest.fixture(params=["sqlite", "session"])
def store(request, tmp_path):
    """Both backends, so every test in the contract section runs against each."""
    if request.param == "sqlite":
        return HoldingsRepository(f"sqlite:///{tmp_path / 'holdings.sqlite'}")
    return SessionHoldingsStore()


# --- Contract: both backends behave the same through the shared interface ---


def test_new_store_is_empty(store):
    assert store.list_holdings() == []


def test_add_returns_saved_holding_with_id_and_utc_timestamps(store):
    saved = store.add_holding(new("tsla", "20"))
    assert saved.id is not None
    assert saved.portfolio_id is not None
    assert saved.ticker == "TSLA"
    assert saved.shares == Decimal("20")
    assert saved.created_at.utcoffset() == timedelta(0)
    assert saved.created_at.tzinfo is UTC
    assert saved.updated_at == saved.created_at


def test_list_is_ordered_by_ticker_and_matches_add_result(store):
    spy = store.add_holding(new("SPY"))
    aapl = store.add_holding(new("AAPL", "3.25"))
    assert store.list_holdings() == [aapl, spy]


def test_shares_keep_their_exact_decimal_text(store):
    store.add_holding(new("TSLA", "0.100000"))
    assert str(store.list_holdings()[0].shares) == "0.100000"


def test_deleted_ids_are_not_reused(store):
    first = store.add_holding(new("TSLA", "1"))
    store.delete_holding(first.id)
    second = store.add_holding(new("TSLA", "1"))
    assert second.id != first.id
    # The old id must stay dead: a stale page holding it cannot reach the new holding.
    with pytest.raises(HoldingNotFoundError):
        store.delete_holding(first.id)
    assert [h.id for h in store.list_holdings()] == [second.id]


def test_deleting_the_newest_holding_does_not_free_its_id(store):
    store.add_holding(new("AAPL", "1"))
    newest = store.add_holding(new("TSLA", "1"))
    store.delete_holding(newest.id)
    assert store.add_holding(new("MSFT", "1")).id > newest.id


def test_ids_are_not_reused_after_replacing_every_holding(store):
    old = store.add_holding(new("TSLA", "1"))
    replaced = store.replace_holdings([new("AAPL", "2")])
    assert replaced[0].id > old.id
    with pytest.raises(HoldingNotFoundError):
        store.update_holding(Holding(id=old.id, ticker="TSLA", shares="5"))


def test_decimal_sum_stays_exact_after_round_trip(store):
    # Floats would give 0.30000000000000004.
    store.add_holding(new("TSLA", "0.1"))
    store.add_holding(new("AAPL", "0.2"))
    assert sum(h.shares for h in store.list_holdings()) == Decimal("0.3")


def test_duplicate_ticker_is_rejected_and_nothing_extra_is_saved(store):
    store.add_holding(new("TSLA", "10"))
    with pytest.raises(DuplicateTickerError):
        store.add_holding(new(" tsla ", "5"))
    holdings = store.list_holdings()
    assert len(holdings) == 1
    assert holdings[0].shares == Decimal("10")


def test_update_changes_shares_and_keeps_created_at(store):
    saved = store.add_holding(new("TSLA", "10"))
    updated = store.update_holding(saved.model_copy(update={"shares": Decimal("12.5")}))
    assert updated.id == saved.id
    assert updated.shares == Decimal("12.5")
    assert updated.created_at == saved.created_at
    assert updated.updated_at >= saved.updated_at
    assert store.list_holdings() == [updated]


def test_update_can_rename_ticker_including_back_to_its_own(store):
    saved = store.add_holding(new("TSLA", "10"))
    assert store.update_holding(saved.model_copy(update={"ticker": "SPY"})).ticker == "SPY"
    again = store.list_holdings()[0]
    assert store.update_holding(again).ticker == "SPY"


def test_update_to_an_existing_ticker_is_rejected(store):
    store.add_holding(new("AAPL", "1"))
    tsla = store.add_holding(new("TSLA", "2"))
    with pytest.raises(DuplicateTickerError):
        store.update_holding(tsla.model_copy(update={"ticker": "AAPL"}))
    assert {h.ticker: h.shares for h in store.list_holdings()} == {
        "AAPL": Decimal("1"),
        "TSLA": Decimal("2"),
    }


def test_update_unknown_id_raises(store):
    with pytest.raises(HoldingNotFoundError):
        store.update_holding(new().model_copy(update={"id": 999}))


def test_update_without_id_raises(store):
    with pytest.raises(ValueError, match="id"):
        store.update_holding(new())


def test_delete_removes_only_that_holding_and_the_ticker_can_return(store):
    keep = store.add_holding(new("AAPL"))
    drop = store.add_holding(new("TSLA"))
    store.delete_holding(drop.id)
    assert store.list_holdings() == [keep]
    assert store.add_holding(new("TSLA", "1")).ticker == "TSLA"


def test_delete_unknown_id_raises(store):
    with pytest.raises(HoldingNotFoundError):
        store.delete_holding(999)


@pytest.mark.parametrize("ticker", ["", "1ABC", "TS LA", "ABCDEFGHIJK", "TSLA$"])
def test_add_rejects_an_invalid_ticker_that_bypassed_model_validation(store, ticker):
    bypassed = new("TSLA").model_copy(update={"ticker": ticker})
    with pytest.raises(ValidationError):
        store.add_holding(bypassed)
    assert store.list_holdings() == []


@pytest.mark.parametrize(
    "shares", [Decimal("0"), Decimal("-1"), Decimal("0.0000001"), Decimal("NaN"), 0.1, True]
)
def test_add_rejects_invalid_shares_that_bypassed_model_validation(store, shares):
    bypassed = new("TSLA").model_copy(update={"shares": shares})
    with pytest.raises(ValidationError):
        store.add_holding(bypassed)
    assert store.list_holdings() == []


def test_add_rejects_an_unvalidated_model_construct_holding(store):
    with pytest.raises(ValidationError):
        store.add_holding(Holding.model_construct(ticker="bad ticker", shares=Decimal("1")))
    assert store.list_holdings() == []


def test_update_rejects_invalid_values_and_leaves_the_saved_holding_unchanged(store):
    saved = store.add_holding(new("TSLA", "10"))
    for bad in (
        saved.model_copy(update={"ticker": "1ABC"}),
        saved.model_copy(update={"shares": Decimal("-5")}),
    ):
        with pytest.raises(ValidationError):
            store.update_holding(bad)
    assert store.list_holdings() == [saved]


BAD_IDS = [pytest.param(True, id="bool"), "1", 1.0, Decimal("1")]


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_update_rejects_a_non_int_id(store, bad_id):
    saved = store.add_holding(new("TSLA", "1"))
    assert saved.id == 1
    with pytest.raises(TypeError, match="id"):
        store.update_holding(saved.model_copy(update={"id": bad_id, "shares": Decimal("9")}))
    assert store.list_holdings() == [saved]


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_delete_rejects_a_non_int_id(store, bad_id):
    saved = store.add_holding(new("TSLA", "1"))
    with pytest.raises(TypeError, match="id"):
        store.delete_holding(bad_id)
    assert store.list_holdings() == [saved]


def test_changing_a_returned_holding_does_not_change_what_is_stored(store):
    saved = store.add_holding(new("TSLA", "10"))
    saved.shares = Decimal("999")
    store.list_holdings()[0].ticker = "HACK"
    assert [(h.ticker, h.shares) for h in store.list_holdings()] == [("TSLA", Decimal("10"))]


def test_both_backends_satisfy_the_storage_interface(tmp_path):
    backends: list[HoldingsStorage] = [
        HoldingsRepository(f"sqlite:///{tmp_path / 'h.sqlite'}"),
        SessionHoldingsStore(),
    ]
    for backend in backends:
        backend.add_holding(new("TSLA"))
        assert [h.ticker for h in backend.list_holdings()] == ["TSLA"]


# --- Session store: isolation and no shared state ---


def test_two_stores_do_not_share_data():
    a = SessionHoldingsStore()
    b = SessionHoldingsStore()
    a.add_holding(new("TSLA"))
    assert b.list_holdings() == []
    b.add_holding(new("TSLA", "7"))
    assert [h.shares for h in a.list_holdings()] == [Decimal("10")]


def test_a_third_store_created_later_starts_empty():
    first = SessionHoldingsStore()
    first.add_holding(new("TSLA"))
    assert SessionHoldingsStore().list_holdings() == []


def test_ids_are_per_store_and_not_reused_after_delete():
    a = SessionHoldingsStore()
    b = SessionHoldingsStore()
    first = a.add_holding(new("AAPL"))
    assert b.add_holding(new("AAPL")).id == first.id == 1
    a.delete_holding(first.id)
    assert a.add_holding(new("AAPL")).id == 2


def test_using_a_store_writes_no_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = SessionHoldingsStore()
    saved = store.add_holding(new("TSLA"))
    store.update_holding(saved.model_copy(update={"shares": Decimal("2")}))
    store.list_holdings()
    store.delete_holding(saved.id)
    assert list(tmp_path.iterdir()) == []


def test_module_keeps_no_mutable_module_level_state():
    mutable = [
        name
        for name, value in vars(session_store_module).items()
        if not name.startswith("__") and isinstance(value, (dict, list, set, bytearray))
    ]
    assert mutable == []


def test_importing_and_using_the_store_does_not_load_streamlit():
    code = (
        "import sys\n"
        "from copilot.db.session_store import SessionHoldingsStore\n"
        "from copilot.domain import Holding\n"
        "s = SessionHoldingsStore()\n"
        "s.add_holding(Holding(ticker='TSLA', shares='1'))\n"
        "assert 'streamlit' not in sys.modules\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
