<<<<<<< HEAD
"""SQLite-backed holdings store for local mode."""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError
from copilot.db.schema import HoldingRow, PortfolioRow, init_schema
from copilot.domain import Holding, HoldingRecord, utc_now


def _record(row: HoldingRow) -> HoldingRecord:
    return HoldingRecord(
        id=row.id,
=======
"""SQLite-backed storage for the single saved portfolio's holdings."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import Connection, Engine, create_engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from copilot.db.protocol import (
    DuplicateTickerError,
    HoldingNotFoundError,
    require_strict_id,
    revalidated,
    validated_replacement,
)
from copilot.db.schema import holdings, metadata, portfolios
from copilot.domain import Holding

DEFAULT_PORTFOLIO_NAME = "My portfolio"
DEFAULT_BENCHMARK = "SPY"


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
        checked = revalidated(holding)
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
        holding_id = require_strict_id(holding.id)
        checked = revalidated(holding)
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
        require_strict_id(holding_id)
        with self._session() as conn:
            result = conn.execute(
                delete(holdings).where(
                    holdings.c.id == holding_id,
                    holdings.c.portfolio_id == self._portfolio_id,
                )
            )
        if result.rowcount == 0:
            raise HoldingNotFoundError(f"no holding with id {holding_id}")

    def replace_holdings(self, new_holdings: list[Holding]) -> list[Holding]:
        """Swap every saved holding for new_holdings in one transaction.

        Inputs are validated before the transaction opens; if any write then fails, the
        transaction rolls back and the original rows, ids and timestamps are untouched.
        """
        checked = validated_replacement(new_holdings)
        now = datetime.now(UTC)
        rows = [
            {
                "portfolio_id": self._portfolio_id,
                "ticker": h.ticker,
                "shares": h.shares,
                "created_at": now,
                "updated_at": now,
            }
            for h in checked
        ]
        try:
            with self._session() as conn:
                conn.execute(delete(holdings).where(holdings.c.portfolio_id == self._portfolio_id))
                for values in rows:
                    new_id = conn.execute(insert(holdings).values(**values)).inserted_primary_key[0]
                    values["id"] = new_id
        except IntegrityError as exc:
            raise DuplicateTickerError("replacement holdings repeat a ticker") from exc
        return sorted((Holding(**values) for values in rows), key=lambda h: h.ticker)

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


def _to_holding(row) -> Holding:
    return Holding(
        id=row.id,
        portfolio_id=row.portfolio_id,
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
        ticker=row.ticker,
        shares=row.shares,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
<<<<<<< HEAD


class HoldingsRepository:
    """CRUD for the one portfolio's holdings, persisted in SQLite."""

    def __init__(
        self,
        engine: Engine,
        *,
        portfolio_name: str = "My Portfolio",
        benchmark_ticker: str = "SPY",
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._engine = engine
        self._clock = clock
        init_schema(engine)
        with Session(engine) as session, session.begin():
            portfolio = session.scalars(select(PortfolioRow).order_by(PortfolioRow.id)).first()
            if portfolio is None:
                portfolio = PortfolioRow(
                    name=portfolio_name, benchmark_ticker=benchmark_ticker, created_at=clock()
                )
                session.add(portfolio)
                session.flush()
            self._portfolio_id = portfolio.id

    def list_holdings(self) -> list[HoldingRecord]:
        with Session(self._engine) as session:
            rows = session.scalars(
                select(HoldingRow)
                .where(HoldingRow.portfolio_id == self._portfolio_id)
                .order_by(HoldingRow.ticker)
            )
            return [_record(row) for row in rows]

    def add_holding(self, holding: Holding) -> HoldingRecord:
        holding = Holding(ticker=holding.ticker, shares=holding.shares)
        now = self._clock()
        row = HoldingRow(
            portfolio_id=self._portfolio_id,
            ticker=holding.ticker,
            shares=holding.shares,
            created_at=now,
            updated_at=now,
        )
        try:
            with Session(self._engine) as session, session.begin():
                session.add(row)
                session.flush()
                return _record(row)
        except IntegrityError:
            raise DuplicateTickerError(f"{holding.ticker} is already in the portfolio") from None

    def update_holding(self, holding_id: int, holding: Holding) -> HoldingRecord:
        holding = Holding(ticker=holding.ticker, shares=holding.shares)
        try:
            with Session(self._engine) as session, session.begin():
                row = self._get_row(session, holding_id)
                row.ticker = holding.ticker
                row.shares = holding.shares
                row.updated_at = self._clock()
                session.flush()
                return _record(row)
        except IntegrityError:
            raise DuplicateTickerError(f"{holding.ticker} is already in the portfolio") from None

    def delete_holding(self, holding_id: int) -> None:
        with Session(self._engine) as session, session.begin():
            session.delete(self._get_row(session, holding_id))

    def _get_row(self, session: Session, holding_id: int) -> HoldingRow:
        row = session.scalars(
            select(HoldingRow).where(
                HoldingRow.id == holding_id, HoldingRow.portfolio_id == self._portfolio_id
            )
        ).first()
        if row is None:
            raise HoldingNotFoundError(f"No holding with id {holding_id}")
        return row
=======
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
