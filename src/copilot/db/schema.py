"""SQLite schema for saved portfolios and holdings."""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.types import TypeDecorator

metadata = MetaData()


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
)
