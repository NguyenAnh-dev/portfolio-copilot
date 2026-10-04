"""Older SQLite databases (holdings table without AUTOINCREMENT) are rejected, untouched.

Every database here is synthetic and lives in a temporary directory.
"""

import sqlite3
from decimal import Decimal

import pytest
from sqlalchemy import create_engine

from copilot.db.repository import HoldingsRepository
from copilot.db.schema import (
    MIGRATION_REQUIRED_MESSAGE,
    DatabaseMigrationRequiredError,
    require_compatible_schema,
)
from copilot.domain import Holding

PORTFOLIOS_DDL = (
    "CREATE TABLE portfolios (id INTEGER NOT NULL, name VARCHAR NOT NULL, "
    "benchmark_ticker VARCHAR NOT NULL, created_at VARCHAR NOT NULL, PRIMARY KEY (id))"
)


def _holdings_ddl(autoincrement: str) -> str:
    """The holdings table as an older (or current) version of the app created it."""
    return (
        f"CREATE TABLE holdings (id INTEGER NOT NULL PRIMARY KEY {autoincrement}, "
        "portfolio_id INTEGER NOT NULL, ticker VARCHAR NOT NULL, shares TEXT NOT NULL, "
        "created_at VARCHAR NOT NULL, updated_at VARCHAR NOT NULL, "
        "CONSTRAINT uq_holdings_portfolio_ticker UNIQUE (portfolio_id, ticker), "
        "FOREIGN KEY(portfolio_id) REFERENCES portfolios (id))"
    )


# Non-contiguous ids, exact Decimal text with trailing zeros, microsecond UTC timestamps.
ROWS = [
    (
        3, 1, "AAPL", "1.500000",
        "2026-01-02T03:04:05.123456+00:00", "2026-02-03T04:05:06.654321+00:00",
    ),
    (9, 1, "MSFT", "0.000001", "2026-01-03T00:00:00+00:00", "2026-01-04T10:11:12.5+00:00"),
]
PORTFOLIO_ROW = (1, "My portfolio", "SPY", "2026-01-01T00:00:00+00:00")


def _make_db(path, autoincrement: str, with_portfolios: bool = True, rows=ROWS) -> None:
    con = sqlite3.connect(path)
    try:
        if with_portfolios:
            con.execute(PORTFOLIOS_DDL)
            con.execute("INSERT INTO portfolios VALUES (?, ?, ?, ?)", PORTFOLIO_ROW)
        # SQLite does not enforce the holdings foreign key by default, so a database without
        # a portfolios table can still be built (it is used to prove create_all never runs).
        con.execute(_holdings_ddl(autoincrement))
        con.executemany("INSERT INTO holdings VALUES (?, ?, ?, ?, ?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _old_db(tmp_path, **kwargs):
    path = tmp_path / "old.sqlite"
    _make_db(path, "", **kwargs)
    return path


def _dump(path):
    """Everything a rejected open must leave alone: schema text and every holding field."""
    con = sqlite3.connect(path)
    try:
        schema = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        holdings = con.execute(
            "SELECT id, portfolio_id, ticker, shares, created_at, updated_at "
            "FROM holdings ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    return schema, holdings


def _url(path) -> str:
    return f"sqlite:///{path}"


# --- rejection -----------------------------------------------------------------------------------


def test_old_schema_without_autoincrement_is_rejected(tmp_path):
    path = _old_db(tmp_path)
    with pytest.raises(DatabaseMigrationRequiredError) as excinfo:
        HoldingsRepository(_url(path))
    assert str(excinfo.value).startswith(MIGRATION_REQUIRED_MESSAGE)
    assert "AUTOINCREMENT" in str(excinfo.value)


def test_the_user_facing_message_is_the_agreed_text():
    assert MIGRATION_REQUIRED_MESSAGE == (
        "This database requires migration. Your saved holdings have not been changed."
    )


@pytest.mark.parametrize("as_engine", [False, True])
def test_rejection_works_for_a_url_and_for_an_engine(tmp_path, as_engine):
    path = _old_db(tmp_path)
    target = create_engine(_url(path)) if as_engine else _url(path)
    with pytest.raises(DatabaseMigrationRequiredError):
        HoldingsRepository(target)


def test_rejection_leaves_the_file_byte_for_byte_unchanged(tmp_path):
    path = _old_db(tmp_path)
    before_bytes = path.read_bytes()
    before = _dump(path)

    for _ in range(2):  # a repeated attempt must not change anything either
        with pytest.raises(DatabaseMigrationRequiredError):
            HoldingsRepository(_url(path))

    assert path.read_bytes() == before_bytes
    assert _dump(path) == before


def test_rejection_preserves_schema_and_every_holding_field(tmp_path):
    path = _old_db(tmp_path)
    with pytest.raises(DatabaseMigrationRequiredError):
        HoldingsRepository(_url(path))

    schema, holdings = _dump(path)
    assert holdings == ROWS  # ids, exact Decimal text and timestamps as written
    assert [row[2] for row in holdings] == ["AAPL", "MSFT"]
    assert Decimal(holdings[0][3]) == Decimal("1.5") and holdings[0][3] == "1.500000"
    names = {name for _, name, _ in schema}
    assert names == {"holdings", "portfolios", "sqlite_autoindex_holdings_1"}
    assert "sqlite_sequence" not in names  # AUTOINCREMENT bookkeeping was never created
    holdings_sql = next(sql for _, name, sql in schema if name == "holdings")
    assert "AUTOINCREMENT" not in holdings_sql.upper()


def test_rejection_does_not_add_missing_tables(tmp_path):
    # create_all would add portfolios to this database if the check ran after it.
    path = tmp_path / "partial.sqlite"
    _make_db(path, "", with_portfolios=False)
    before_bytes = path.read_bytes()

    with pytest.raises(DatabaseMigrationRequiredError):
        HoldingsRepository(_url(path))

    assert path.read_bytes() == before_bytes
    assert {name for _, name, _ in _dump(path)[0]} == {"holdings", "sqlite_autoindex_holdings_1"}


def test_an_empty_old_holdings_table_is_still_rejected(tmp_path):
    path = tmp_path / "empty_old.sqlite"
    _make_db(path, "", rows=[])
    with pytest.raises(DatabaseMigrationRequiredError):
        HoldingsRepository(_url(path))


# --- databases that must keep working ------------------------------------------------------------


def test_fresh_database_initializes_with_autoincrement(tmp_path):
    path = tmp_path / "fresh.sqlite"
    repo = HoldingsRepository(_url(path))
    saved = repo.add_holding(Holding(ticker="aapl", shares="2.5"))
    assert [(h.ticker, str(h.shares)) for h in repo.list_holdings()] == [("AAPL", "2.5")]
    ddl = _dump(path)[0]
    assert "AUTOINCREMENT" in next(sql for _, name, sql in ddl if name == "holdings").upper()
    repo.delete_holding(saved.id)
    assert repo.add_holding(Holding(ticker="AAPL", shares="1")).id > saved.id


def test_a_fresh_database_file_is_accepted_by_the_check_itself(tmp_path):
    require_compatible_schema(create_engine(_url(tmp_path / "nothing_yet.sqlite")))


@pytest.mark.parametrize("keyword", ["AUTOINCREMENT", "autoincrement"])
def test_compatible_existing_database_keeps_working_and_its_data(tmp_path, keyword):
    path = tmp_path / "current.sqlite"
    _make_db(path, keyword)
    before = _dump(path)

    repo = HoldingsRepository(_url(path))

    listed = repo.list_holdings()
    assert [(h.id, h.ticker, str(h.shares)) for h in listed] == [
        (3, "AAPL", "1.500000"),
        (9, "MSFT", "0.000001"),
    ]
    assert listed[0].created_at.isoformat() == "2026-01-02T03:04:05.123456+00:00"
    assert listed[1].updated_at.isoformat() == "2026-01-04T10:11:12.500000+00:00"
    assert _dump(path)[1] == before[1]  # opening it did not alter any holding

    added = repo.add_holding(Holding(ticker="SPY", shares="4"))
    assert added.id > 9
    repo.delete_holding(added.id)
    assert repo.add_holding(Holding(ticker="SPY", shares="4")).id > added.id
