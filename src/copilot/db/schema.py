"""SQLite schema for saved portfolios and holdings."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Column,
    Engine,
    ForeignKey,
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
