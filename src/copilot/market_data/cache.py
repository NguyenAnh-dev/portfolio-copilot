"""SQLite cache of complete price fetches and security metadata.

Each fetch is stored once under a new `fetch_id` and never changed. A per-ticker pointer names
the current fetch and is switched in the same transaction that stores a new one, so a reader
sees either the old fetch or the new one, never bars from both.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd
from sqlalchemy import (
    Connection,
    Engine,
    Select,
    create_engine,
    delete,
    insert,
    select,
    update,
)

from copilot.db.repository import _enable_sqlite_foreign_keys
from copilot.db.schema import (
    current_price_fetch,
    metadata,
    price_bars,
    price_series,
    require_compatible_schema,
    security_info,
)
from copilot.market_data.provider import PriceSeries, SecurityInfo

_AUTOCOMMIT_MESSAGE = (
    "PriceCache needs transactional connections; autocommit engines are not supported"
)


class UnsupportedEngineError(ValueError):
    """The engine's connections cannot hold a transaction, so stores would not be atomic."""


@dataclass(frozen=True)
class CachedFetch:
    """One complete stored fetch: the series, its version id, and the range that was asked for."""

    series: PriceSeries
    fetch_id: str
    fetched_at: datetime
    requested_start: date
    requested_end: date


@dataclass(frozen=True)
class CachedInfo:
    info: SecurityInfo
    fetched_at: datetime


class PriceCache:
    """Versioned storage for price fetches and security metadata.

    Takes an Engine or a SQLAlchemy URL; it never reads settings itself.
    """

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine) if isinstance(engine, str) else engine
        # Same rule as the holdings repository: refuse an old database before create_all.
        require_compatible_schema(self._engine)
        # Refuse an autocommit engine before create_all, so a rejected engine changes nothing.
        with self._session():
            pass
        metadata.create_all(self._engine)

    def store(
        self,
        series: PriceSeries,
        requested_start: date,
        requested_end: date,
        fetched_at: datetime,
    ) -> CachedFetch:
        """Store a complete fetch and make it the ticker's current one, in one transaction."""
        if requested_start > requested_end:
            raise ValueError(f"requested_start {requested_start} is after {requested_end}")
        if series.first_date < requested_start or series.last_date > requested_end:
            raise ValueError(
                f"{series.ticker} bars {series.first_date}..{series.last_date} fall outside "
                f"the requested range {requested_start}..{requested_end}"
            )
        fetch_id = uuid.uuid4().hex
        frame = series.to_frame()
        bars = [
            {
                "ticker": series.ticker,
                "fetch_id": fetch_id,
                "session_date": ts.date(),
                "close": float(close),
                "adj_close": float(adj_close),
            }
            for ts, close, adj_close in zip(
                frame.index, frame["close"], frame["adj_close"], strict=True
            )
        ]
        with self._session() as conn:
            conn.execute(
                insert(price_series).values(
                    fetch_id=fetch_id,
                    ticker=series.ticker,
                    fetched_at=fetched_at,
                    source=series.source,
                    first_date=series.first_date,
                    last_date=series.last_date,
                    requested_start=requested_start,
                    requested_end=requested_end,
                )
            )
            conn.execute(insert(price_bars), bars)
            _point_current(conn, series.ticker, fetch_id)
        return CachedFetch(series, fetch_id, fetched_at, requested_start, requested_end)

    def load_current(self, ticker: str) -> CachedFetch | None:
        """The ticker's current fetch, or None if nothing is cached.

        One statement joins the pointer to its bars, so the result is read from one snapshot.
        """
        query = (
            _fetch_query()
            .join(
                current_price_fetch,
                (current_price_fetch.c.ticker == price_series.c.ticker)
                & (current_price_fetch.c.fetch_id == price_series.c.fetch_id),
            )
            .where(current_price_fetch.c.ticker == ticker)
        )
        with self._session() as conn:
            rows = conn.execute(query).all()
        return _to_fetch(ticker, rows)

    def load_fetch(self, ticker: str, fetch_id: str) -> CachedFetch | None:
        """A specific fetch, current or superseded, or None if it does not exist."""
        query = _fetch_query().where(
            price_series.c.ticker == ticker, price_series.c.fetch_id == fetch_id
        )
        with self._session() as conn:
            rows = conn.execute(query).all()
        return _to_fetch(ticker, rows)

    def store_info(self, info: SecurityInfo, fetched_at: datetime) -> CachedInfo:
        """Replace the ticker's cached metadata, in one transaction."""
        with self._session() as conn:
            conn.execute(delete(security_info).where(security_info.c.ticker == info.ticker))
            conn.execute(
                insert(security_info).values(
                    ticker=info.ticker,
                    name=info.name,
                    quote_type=info.quote_type,
                    currency=info.currency,
                    exchange=info.exchange,
                    exchange_name=info.exchange_name,
                    fetched_at=fetched_at,
                )
            )
        return CachedInfo(info, fetched_at)

    def load_info(self, ticker: str) -> CachedInfo | None:
        with self._session() as conn:
            row = conn.execute(
                select(security_info).where(security_info.c.ticker == ticker)
            ).one_or_none()
        if row is None:
            return None
        info = SecurityInfo(
            ticker=row.ticker,
            name=row.name,
            quote_type=row.quote_type,
            currency=row.currency,
            exchange=row.exchange,
            exchange_name=row.exchange_name,
        )
        return CachedInfo(info, row.fetched_at)

    @contextmanager
    def _session(self) -> Iterator[Connection]:
        """One transaction with SQLite foreign keys on; commits on success, rolls back on error.

        Refuses a connection in autocommit mode before anything is written, because each
        statement would then commit on its own and a failed store could not be rolled back.
        """
        with self._engine.connect() as conn:
            if self._engine.dialect.name == "sqlite":
                _enable_sqlite_foreign_keys(conn)
                _require_sqlite_transactions(conn)
            elif conn.get_isolation_level() == "AUTOCOMMIT":
                raise UnsupportedEngineError(_AUTOCOMMIT_MESSAGE)
            yield conn
            conn.commit()


def _require_sqlite_transactions(conn: Connection) -> None:
    # SQLAlchemy reports SERIALIZABLE either way, so the driver connection is checked directly:
    # `autocommit=True` (driver) and `isolation_level=None` (SQLAlchemy's AUTOCOMMIT) both
    # commit each statement on its own.
    raw = conn.connection.dbapi_connection
    if raw.autocommit is True or (raw.autocommit is not False and raw.isolation_level is None):
        raise UnsupportedEngineError(_AUTOCOMMIT_MESSAGE)


def _fetch_query() -> Select:
    """A fetch's metadata joined to its bars, one row per bar in date order."""
    return (
        select(
            price_series.c.fetch_id,
            price_series.c.fetched_at,
            price_series.c.source,
            price_series.c.requested_start,
            price_series.c.requested_end,
            price_bars.c.session_date,
            price_bars.c.close,
            price_bars.c.adj_close,
        )
        .select_from(price_series)
        .join(
            price_bars,
            (price_bars.c.ticker == price_series.c.ticker)
            & (price_bars.c.fetch_id == price_series.c.fetch_id),
        )
        .order_by(price_bars.c.session_date)
    )


def _point_current(conn: Connection, ticker: str, fetch_id: str) -> None:
    result = conn.execute(
        update(current_price_fetch)
        .where(current_price_fetch.c.ticker == ticker)
        .values(fetch_id=fetch_id)
    )
    if result.rowcount == 0:
        conn.execute(insert(current_price_fetch).values(ticker=ticker, fetch_id=fetch_id))


def _to_fetch(ticker: str, rows: list) -> CachedFetch | None:
    if not rows:
        return None
    first = rows[0]
    frame = pd.DataFrame(
        {
            "close": [row.close for row in rows],
            "adj_close": [row.adj_close for row in rows],
        },
        index=pd.DatetimeIndex([pd.Timestamp(row.session_date) for row in rows]),
    )
    # Rebuilding through PriceSeries re-validates what was read back from the database.
    series = PriceSeries(ticker=ticker, source=first.source, data=frame)
    return CachedFetch(
        series=series,
        fetch_id=first.fetch_id,
        fetched_at=first.fetched_at,
        requested_start=first.requested_start,
        requested_end=first.requested_end,
    )
