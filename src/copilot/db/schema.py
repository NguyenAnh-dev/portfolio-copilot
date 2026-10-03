<<<<<<< HEAD
"""SQLite schema for portfolios and holdings (SQLAlchemy 2.0)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, ForeignKey, String, TypeDecorator, UniqueConstraint, create_engine
from sqlalchemy import event as sa_event
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class DecimalText(TypeDecorator):
    """Decimal stored as TEXT, so fractional shares round-trip exactly (never as a float)."""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Any) -> str | None:
=======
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
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise TypeError("DecimalText only stores Decimal values")
        return str(value)

<<<<<<< HEAD
    def process_result_value(self, value: str | None, dialect: Any) -> Decimal | None:
        return None if value is None else Decimal(value)


class UtcIsoDateTime(TypeDecorator):
    """Timezone-aware datetime stored as a UTC ISO-8601 string."""
=======
    def process_result_value(self, value: str | None, dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class UtcIsoText(TypeDecorator):
    """Stores a timezone-aware datetime as UTC ISO-8601 text."""
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484

    impl = String
    cache_ok = True

<<<<<<< HEAD
    def process_bind_param(self, value: datetime | None, dialect: Any) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(UTC).isoformat()

    def process_result_value(self, value: str | None, dialect: Any) -> datetime | None:
        return None if value is None else datetime.fromisoformat(value)


class Base(DeclarativeBase):
    pass


class PortfolioRow(Base):
    __tablename__ = "portfolios"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    benchmark_ticker: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UtcIsoDateTime)


class HoldingRow(Base):
    __tablename__ = "holdings"
    __table_args__ = (
        UniqueConstraint("portfolio_id", "ticker"),
        {"sqlite_autoincrement": True},  # ids are never reused after a delete
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    ticker: Mapped[str] = mapped_column(String)
    shares: Mapped[Decimal] = mapped_column(DecimalText)
    created_at: Mapped[datetime] = mapped_column(UtcIsoDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcIsoDateTime)


def create_sqlite_engine(path: str | Path) -> Engine:
    """An engine for a SQLite file, creating its folder and enforcing foreign keys."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))

    @sa_event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def init_schema(engine: Engine) -> None:
    """Create the tables if they do not exist yet."""
    Base.metadata.create_all(engine)
=======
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
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
