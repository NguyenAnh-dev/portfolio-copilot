from datetime import UTC, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from copilot.db.repository import (
    DuplicateTickerError,
    HoldingNotFoundError,
    HoldingsRepository,
)
from copilot.domain import Holding


@pytest.fixture
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'holdings.sqlite'}"


@pytest.fixture
def repo(db_url):
    return HoldingsRepository(db_url)


def new(ticker="TSLA", shares="10"):
    return Holding(ticker=ticker, shares=shares)


def test_new_repository_is_empty(repo):
    assert repo.list_holdings() == []


def test_add_returns_saved_holding_with_id_and_utc_timestamps(repo):
    saved = repo.add_holding(new("tsla", "20"))
    assert saved.id is not None
    assert saved.portfolio_id is not None
    assert saved.ticker == "TSLA"
    assert saved.shares == Decimal("20")
    assert saved.created_at.utcoffset() == timedelta(0)
    assert saved.created_at.tzinfo is UTC
    assert saved.updated_at == saved.created_at


def test_list_returns_added_holdings_ordered_by_ticker(repo):
    repo.add_holding(new("TSLA"))
    repo.add_holding(new("AAPL"))
    repo.add_holding(new("SPY"))
    assert [h.ticker for h in repo.list_holdings()] == ["AAPL", "SPY", "TSLA"]


def test_listed_holding_matches_the_one_returned_by_add(repo):
    saved = repo.add_holding(new("AAPL", "3.25"))
    assert repo.list_holdings() == [saved]


def test_duplicate_ticker_is_rejected_and_nothing_extra_is_saved(repo):
    repo.add_holding(new("TSLA", "10"))
    with pytest.raises(DuplicateTickerError):
        repo.add_holding(new(" tsla ", "5"))
    holdings = repo.list_holdings()
    assert len(holdings) == 1
    assert holdings[0].shares == Decimal("10")


def test_update_changes_shares_and_bumps_updated_at_only(repo):
    saved = repo.add_holding(new("TSLA", "10"))
    updated = repo.update_holding(saved.model_copy(update={"shares": Decimal("12.5")}))
    assert updated.id == saved.id
    assert updated.shares == Decimal("12.5")
    assert updated.created_at == saved.created_at
    assert updated.updated_at >= saved.updated_at
    assert repo.list_holdings() == [updated]


def test_update_can_rename_ticker(repo):
    saved = repo.add_holding(new("TSLA", "10"))
    updated = repo.update_holding(saved.model_copy(update={"ticker": "SPY"}))
    assert updated.ticker == "SPY"
    assert [h.ticker for h in repo.list_holdings()] == ["SPY"]


def test_update_to_an_existing_ticker_is_rejected(repo):
    repo.add_holding(new("AAPL", "1"))
    tsla = repo.add_holding(new("TSLA", "2"))
    with pytest.raises(DuplicateTickerError):
        repo.update_holding(tsla.model_copy(update={"ticker": "AAPL"}))
    assert {h.ticker: h.shares for h in repo.list_holdings()} == {
        "AAPL": Decimal("1"),
        "TSLA": Decimal("2"),
    }


def test_update_unknown_id_raises(repo):
    ghost = new().model_copy(update={"id": 999})
    with pytest.raises(HoldingNotFoundError):
        repo.update_holding(ghost)


def test_update_without_id_raises(repo):
    with pytest.raises(ValueError, match="id"):
        repo.update_holding(new())


def test_delete_removes_only_that_holding(repo):
    keep = repo.add_holding(new("AAPL"))
    drop = repo.add_holding(new("TSLA"))
    repo.delete_holding(drop.id)
    assert repo.list_holdings() == [keep]


def test_deleted_ticker_can_be_added_again(repo):
    saved = repo.add_holding(new("TSLA"))
    repo.delete_holding(saved.id)
    assert repo.add_holding(new("TSLA", "1")).ticker == "TSLA"


def test_delete_unknown_id_raises(repo):
    with pytest.raises(HoldingNotFoundError):
        repo.delete_holding(999)


@pytest.mark.parametrize(
    "shares",
    ["0.000001", "123456.123456", "1.5", "1.500000", "7", "1000000", "0.1"],
)
def test_shares_round_trip_exactly(repo, shares):
    repo.add_holding(new("TSLA", shares))
    stored = repo.list_holdings()[0].shares
    assert stored == Decimal(shares)
    assert str(stored) == shares


def test_shares_are_stored_as_text_not_floats(db_url):
    repo = HoldingsRepository(db_url)
    repo.add_holding(new("TSLA", "0.1"))
    with create_engine(db_url).connect() as conn:
        raw_type, raw_value = conn.execute(
            text("SELECT typeof(shares), shares FROM holdings")
        ).one()
    assert raw_type == "text"
    assert raw_value == "0.1"


def test_data_survives_reopening_the_same_database_file(db_url):
    first = HoldingsRepository(db_url)
    saved = first.add_holding(new("TSLA", "0.123456"))
    first._engine.dispose()

    reopened = HoldingsRepository(db_url)
    assert reopened.list_holdings() == [saved]


def test_reopening_does_not_create_a_second_portfolio(db_url):
    HoldingsRepository(db_url)
    HoldingsRepository(db_url)
    with create_engine(db_url).connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM portfolios")).scalar_one() == 1


def test_default_portfolio_uses_spy_benchmark(db_url):
    HoldingsRepository(db_url)
    with create_engine(db_url).connect() as conn:
        assert conn.execute(text("SELECT benchmark_ticker FROM portfolios")).scalar_one() == "SPY"


def test_holdings_table_uses_sqlite_autoincrement(db_url):
    HoldingsRepository(db_url)
    with create_engine(db_url).connect() as conn:
        ddl = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name='holdings'")
        ).scalar_one()
    assert "AUTOINCREMENT" in ddl


def test_ids_stay_unique_across_a_reopened_database(db_url):
    first = HoldingsRepository(db_url)
    newest = first.add_holding(new("TSLA"))
    first.delete_holding(newest.id)
    reopened = HoldingsRepository(db_url)
    assert reopened.add_holding(new("TSLA")).id > newest.id


def test_separate_database_files_do_not_share_data(tmp_path):
    a = HoldingsRepository(f"sqlite:///{tmp_path / 'a.sqlite'}")
    b = HoldingsRepository(f"sqlite:///{tmp_path / 'b.sqlite'}")
    a.add_holding(new("TSLA"))
    assert b.list_holdings() == []


def test_database_rejects_a_duplicate_ticker_even_without_the_repository(db_url):
    repo = HoldingsRepository(db_url)
    saved = repo.add_holding(new("TSLA"))
    with create_engine(db_url).begin() as conn:
        with pytest.raises(Exception, match="UNIQUE"):
            conn.execute(
                text(
                    "INSERT INTO holdings (portfolio_id, ticker, shares, created_at, updated_at)"
                    " VALUES (:p, 'TSLA', '1', 'x', 'x')"
                ),
                {"p": saved.portfolio_id},
            )


# --- Regression: values are re-validated and normalized before any write ---


def test_add_normalizes_a_ticker_assigned_after_construction(repo):
    holding = new("TSLA")
    holding.ticker = " tsla "  # assignment is validated and normalized by Holding
    assert repo.add_holding(holding).ticker == "TSLA"
    assert [h.ticker for h in repo.list_holdings()] == ["TSLA"]


@pytest.mark.parametrize("ticker", ["", "1ABC", "TS LA", "ABCDEFGHIJK", "TSLA$"])
def test_add_rejects_an_invalid_ticker_that_bypassed_model_validation(repo, ticker):
    holding = new("TSLA")
    holding = holding.model_copy(update={"ticker": ticker})  # model_copy skips validation
    with pytest.raises(ValidationError):
        repo.add_holding(holding)
    assert repo.list_holdings() == []


@pytest.mark.parametrize(
    "shares", [Decimal("0"), Decimal("-1"), Decimal("0.0000001"), Decimal("NaN"), 0.1, True]
)
def test_add_rejects_invalid_shares_that_bypassed_model_validation(repo, shares):
    holding = new("TSLA")
    holding = holding.model_copy(update={"shares": shares})  # model_copy skips validation
    with pytest.raises(ValidationError):
        repo.add_holding(holding)
    assert repo.list_holdings() == []


def test_add_rejects_an_unvalidated_model_construct_holding(repo):
    bypassed = Holding.model_construct(ticker="bad ticker", shares=Decimal("1"))
    with pytest.raises(ValidationError):
        repo.add_holding(bypassed)
    assert repo.list_holdings() == []


def test_update_normalizes_a_ticker_assigned_after_construction(repo):
    saved = repo.add_holding(new("TSLA", "10"))
    saved.ticker = " spy "
    updated = repo.update_holding(saved)
    assert updated.ticker == "SPY"
    assert [h.ticker for h in repo.list_holdings()] == ["SPY"]


def test_update_rejects_invalid_values_and_leaves_the_saved_row_unchanged(repo):
    saved = repo.add_holding(new("TSLA", "10"))
    bad_ticker = saved.model_copy(update={"ticker": "1ABC"})
    bad_shares = saved.model_copy(update={"shares": Decimal("-5")})
    for bad in (bad_ticker, bad_shares):
        with pytest.raises(ValidationError):
            repo.update_holding(bad)
    assert repo.list_holdings() == [saved]


# --- Regression: foreign keys are enforced even on an engine that was used before ---


def test_foreign_keys_are_enforced_on_an_engine_with_a_previously_pooled_connection(db_url):
    engine = create_engine(db_url)
    with engine.connect() as conn:  # leaves a pooled connection that never saw the pragma
        conn.execute(text("SELECT 1"))
    repo = HoldingsRepository(engine)

    with repo._session() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with repo._session() as conn:
            conn.execute(
                text(
                    "INSERT INTO holdings (portfolio_id, ticker, shares, created_at, updated_at)"
                    " VALUES (999, 'ORPH', '1', 'x', 'x')"
                )
            )
    assert repo.list_holdings() == []


def test_foreign_keys_stay_enforced_after_the_connection_is_reused(db_url):
    repo = HoldingsRepository(db_url)
    repo.add_holding(new("TSLA"))
    repo.list_holdings()
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with repo._session() as conn:
            conn.execute(
                text(
                    "INSERT INTO holdings (portfolio_id, ticker, shares, created_at, updated_at)"
                    " VALUES (999, 'ORPH', '1', 'x', 'x')"
                )
            )


def test_repository_registers_no_listeners_on_the_callers_engine(db_url):
    engine = create_engine(db_url)
    before = len(engine.pool.dispatch.connect)
    HoldingsRepository(engine)
    HoldingsRepository(engine)
    assert len(engine.pool.dispatch.connect) == before


# --- Regression: foreign keys hold for SQLite drivers opened with autocommit=False ---

ENGINE_OPTIONS = [
    pytest.param({}, id="default"),
    pytest.param({"autocommit": False}, id="autocommit-false"),
]


@pytest.fixture(params=ENGINE_OPTIONS)
def option_repo(request, db_url):
    engine = create_engine(db_url, connect_args=request.param)
    return HoldingsRepository(engine)


def test_foreign_key_pragma_is_on_for_every_connection_option(option_repo):
    with option_repo._session() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1


def test_orphan_insert_is_rejected_and_not_saved(option_repo):
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with option_repo._session() as conn:
            conn.execute(
                text(
                    "INSERT INTO holdings (portfolio_id, ticker, shares, created_at, updated_at)"
                    " VALUES (999, 'ORPH', '1', 'x', 'x')"
                )
            )
    assert option_repo.list_holdings() == []


def test_moving_a_holding_to_a_missing_portfolio_is_rejected(option_repo):
    saved = option_repo.add_holding(new("TSLA", "3"))
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with option_repo._session() as conn:
            conn.execute(text("UPDATE holdings SET portfolio_id = 999"))
    assert option_repo.list_holdings() == [saved]


def test_deleting_a_portfolio_that_still_has_holdings_is_rejected(option_repo):
    saved = option_repo.add_holding(new("TSLA", "3"))
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        with option_repo._session() as conn:
            conn.execute(text("DELETE FROM portfolios"))
    assert option_repo.list_holdings() == [saved]


def test_repository_operations_still_work_with_autocommit_false(db_url):
    repo = HoldingsRepository(create_engine(db_url, connect_args={"autocommit": False}))
    saved = repo.add_holding(new("TSLA", "1.5"))
    updated = repo.update_holding(saved.model_copy(update={"shares": Decimal("2")}))
    assert repo.list_holdings() == [updated]
    repo.delete_holding(saved.id)
    assert repo.list_holdings() == []
    reopened = HoldingsRepository(create_engine(db_url))
    assert reopened.list_holdings() == []


# --- Regression: update/delete IDs must be real ints (Holding.id is StrictInt) ---

BAD_IDS = [pytest.param(True, id="bool"), "1", 1.0, Decimal("1")]


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_update_rejects_a_non_int_id_and_leaves_the_row_unchanged(repo, bad_id):
    saved = repo.add_holding(new("TSLA", "1"))
    assert saved.id == 1
    with pytest.raises(TypeError, match="id"):
        repo.update_holding(saved.model_copy(update={"id": bad_id, "shares": Decimal("9")}))
    assert repo.list_holdings() == [saved]


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_delete_rejects_a_non_int_id_and_leaves_the_row_in_place(repo, bad_id):
    saved = repo.add_holding(new("TSLA", "1"))
    assert saved.id == 1
    with pytest.raises(TypeError, match="id"):
        repo.delete_holding(bad_id)
    assert repo.list_holdings() == [saved]
