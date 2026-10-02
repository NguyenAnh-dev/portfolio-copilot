"""SQLite-backed storage for the single saved portfolio's holdings."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import Connection, Engine, create_engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from copilot.db.schema import holdings, metadata, portfolios
from copilot.domain import Holding

DEFAULT_PORTFOLIO_NAME = "My portfolio"
DEFAULT_BENCHMARK = "SPY"


class DuplicateTickerError(ValueError):
    """The ticker is already held in this portfolio."""


class HoldingNotFoundError(LookupError):
    """No saved holding has the requested id."""


class HoldingsRepository:
    """CRUD for the holdings of the one saved portfolio.

    Takes an Engine or a SQLAlchemy URL so the caller (the app or a test) chooses the
    database file; the repository never reads settings or secrets itself.
    """

    def __init__(self, engine: Engine | str) -> None:
        self._engine = create_engine(engine) if isinstance(engine, str) else engine
        metadata.create_all(self._engine)
        self._portfolio_id = self._ensure_portfolio()

    def list_holdings(self) -> list[Holding]:
        with self._session() as conn:
            rows = conn.execute(
                select(holdings)
                .where(holdings.c.portfolio_id == self._portfolio_id)
                .order_by(holdings.c.ticker)
            ).all()
        return [_to_holding(row) for row in rows]

    def add_holding(self, holding: Holding) -> Holding:
        """Save a new holding; any id and timestamps on the input are ignored."""
        checked = _revalidated(holding)
        now = datetime.now(UTC)
        values = {
            "portfolio_id": self._portfolio_id,
            "ticker": checked.ticker,
            "shares": checked.shares,
            "created_at": now,
            "updated_at": now,
        }
        try:
            with self._session() as conn:
                new_id = conn.execute(insert(holdings).values(**values)).inserted_primary_key[0]
        except IntegrityError as exc:
            raise DuplicateTickerError(f"{checked.ticker} is already in the portfolio") from exc
        return Holding(id=new_id, **values)

    def update_holding(self, holding: Holding) -> Holding:
        """Save new ticker and shares for the holding with the same id."""
        if holding.id is None:
            raise ValueError("holding must have an id to be updated")
        holding_id = _require_strict_id(holding.id)
        checked = _revalidated(holding)
        try:
            with self._session() as conn:
                result = conn.execute(
                    update(holdings)
                    .where(
                        holdings.c.id == holding_id,
                        holdings.c.portfolio_id == self._portfolio_id,
                    )
                    .values(
                        ticker=checked.ticker,
                        shares=checked.shares,
                        updated_at=datetime.now(UTC),
                    )
                )
                if result.rowcount == 0:
                    raise HoldingNotFoundError(f"no holding with id {holding_id}")
                row = conn.execute(select(holdings).where(holdings.c.id == holding_id)).one()
        except IntegrityError as exc:
            raise DuplicateTickerError(f"{checked.ticker} is already in the portfolio") from exc
        return _to_holding(row)

    def delete_holding(self, holding_id: int) -> None:
        _require_strict_id(holding_id)
        with self._session() as conn:
            result = conn.execute(
                delete(holdings).where(
                    holdings.c.id == holding_id,
                    holdings.c.portfolio_id == self._portfolio_id,
                )
            )
        if result.rowcount == 0:
            raise HoldingNotFoundError(f"no holding with id {holding_id}")

    @contextmanager
    def _session(self) -> Iterator[Connection]:
        """One transaction on a connection with SQLite foreign keys switched on.

        The pragma is set on every checkout rather than once per new connection, so it also
        holds for an engine that already has pooled connections, and nothing is registered on
        the caller's engine. SQLite ignores it inside a transaction, and a driver connection
        opened with autocommit=False keeps a transaction open at all times, so it is set on the
        raw DBAPI connection between two commits and then read back. Commits on success;
        leaving on an error rolls back.
        """
        with self._engine.connect() as conn:
            if self._engine.dialect.name == "sqlite":
                _enable_sqlite_foreign_keys(conn)
            yield conn
            conn.commit()

    def _ensure_portfolio(self) -> int:
        with self._session() as conn:
            existing = conn.execute(select(portfolios.c.id).order_by(portfolios.c.id)).first()
            if existing is not None:
                return existing[0]
            return conn.execute(
                insert(portfolios).values(
                    name=DEFAULT_PORTFOLIO_NAME,
                    benchmark_ticker=DEFAULT_BENCHMARK,
                    created_at=datetime.now(UTC),
                )
            ).inserted_primary_key[0]


def _enable_sqlite_foreign_keys(conn: Connection) -> None:
    raw = conn.connection.dbapi_connection
    # With autocommit=False the driver reopens a transaction right after every commit, so the
    # pragma would be ignored. Switch to autocommit (which also ends the open transaction),
    # set it, then restore the caller's mode.
    original_mode = raw.autocommit
    raw.autocommit = True
    try:
        cursor = raw.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA foreign_keys")
            enabled = cursor.fetchone()[0]
        finally:
            cursor.close()
    finally:
        raw.autocommit = original_mode
    if enabled != 1:
        raise RuntimeError("could not enable SQLite foreign key enforcement")


def _require_strict_id(value: object) -> int:
    """Accept only a real int, matching Holding.id (StrictInt); bool, str, float are rejected.

    Without this, True would compare equal to 1 in SQL and silently address holding 1.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"holding id must be an int, not {type(value).__name__}")
    return value


def _revalidated(holding: Holding) -> Holding:
    """Re-run Holding's validation and normalization on its current field values.

    Holding does not validate on assignment, so a mutated or model_construct()-built instance
    can hold an un-normalized ticker or invalid shares; nothing reaches the database unchecked.
    """
    return Holding(ticker=holding.ticker, shares=holding.shares)


def _to_holding(row) -> Holding:
    return Holding(
        id=row.id,
        portfolio_id=row.portfolio_id,
        ticker=row.ticker,
        shares=row.shares,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
