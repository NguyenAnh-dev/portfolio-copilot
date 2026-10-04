"""SQLite schema for saved portfolios and holdings, and the versioned market-data cache."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Column,
    Date,
    Engine,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.types import TypeDecorator

metadata = MetaData()

MIGRATION_REQUIRED_MESSAGE = (
    "This database requires migration. Your saved holdings have not been changed."
)


class DatabaseMigrationRequiredError(RuntimeError):
    """An existing database predates the current schema and must be migrated before use."""


def require_compatible_schema(engine: Engine) -> None:
    """Refuse an existing SQLite database whose holdings table lacks AUTOINCREMENT.

    Read-only: it only selects from sqlite_master, so it must run before anything that could
    change the database (such as metadata.create_all). Without AUTOINCREMENT, SQLite can reuse
    the id of a deleted row, which would let a stale page address a different holding. There is
    no migration yet, so the database is left exactly as it is. A missing table (a fresh
    database) is fine.
    """
    if engine.dialect.name != "sqlite":
        return
    with engine.connect() as conn:
        ddl = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'holdings'")
        ).scalar_one_or_none()
    if ddl is not None and "AUTOINCREMENT" not in ddl.upper():
        raise DatabaseMigrationRequiredError(
            f"{MIGRATION_REQUIRED_MESSAGE} (the holdings table was created without "
            "AUTOINCREMENT; no migration is available yet)"
        )


class DecimalText(TypeDecorator):
    """Stores a Decimal as its exact text, so fractional shares round-trip unchanged."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise TypeError("DecimalText only stores Decimal values")
        return str(value)

    def process_result_value(self, value: str | None, dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class UtcIsoText(TypeDecorator):
    """Stores a timezone-aware datetime as UTC ISO-8601 text."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(UTC).isoformat()

    def process_result_value(self, value: str | None, dialect) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value).astimezone(UTC)


portfolios = Table(
    "portfolios",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String, nullable=False),
    Column("benchmark_ticker", String, nullable=False),
    Column("created_at", UtcIsoText, nullable=False),
)

holdings = Table(
    "holdings",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("portfolio_id", Integer, ForeignKey("portfolios.id"), nullable=False),
    Column("ticker", String, nullable=False),
    Column("shares", DecimalText, nullable=False),
    Column("created_at", UtcIsoText, nullable=False),
    Column("updated_at", UtcIsoText, nullable=False),
    UniqueConstraint("portfolio_id", "ticker", name="uq_holdings_portfolio_ticker"),
    # AUTOINCREMENT: ids are never reused, so a stale page cannot address a different holding.
    sqlite_autoincrement=True,
)

# One row per complete fetch. Rows are never updated or deleted, so a fetch_id always names
# the same bars; superseded fetches stay available for reproducing an earlier data_version.
price_series = Table(
    "price_series",
    metadata,
    Column("fetch_id", String, primary_key=True),
    Column("ticker", String, nullable=False),
    Column("fetched_at", UtcIsoText, nullable=False),
    Column("source", String, nullable=False),
    Column("first_date", Date, nullable=False),
    Column("last_date", Date, nullable=False),
    # The range asked of the provider, which can be wider than the bars it returned.
    Column("requested_start", Date, nullable=False),
    Column("requested_end", Date, nullable=False),
    UniqueConstraint("ticker", "fetch_id", name="uq_price_series_ticker_fetch"),
)

price_bars = Table(
    "price_bars",
    metadata,
    Column("ticker", String, primary_key=True),
    Column("fetch_id", String, primary_key=True),
    Column("session_date", Date, primary_key=True),
    Column("close", Float, nullable=False),
    Column("adj_close", Float, nullable=False),
    ForeignKeyConstraint(["ticker", "fetch_id"], ["price_series.ticker", "price_series.fetch_id"]),
)

# Exactly one current fetch per ticker: the ticker is the key, and switching versions is a
# single-row change in the same transaction that stores the new fetch.
current_price_fetch = Table(
    "current_price_fetch",
    metadata,
    Column("ticker", String, primary_key=True),
    Column("fetch_id", String, nullable=False),
    ForeignKeyConstraint(["ticker", "fetch_id"], ["price_series.ticker", "price_series.fetch_id"]),
)

security_info = Table(
    "security_info",
    metadata,
    Column("ticker", String, primary_key=True),
    Column("name", String),
    Column("quote_type", String),
    Column("currency", String),
    Column("exchange", String),
    Column("exchange_name", String),
    Column("fetched_at", UtcIsoText, nullable=False),
)
