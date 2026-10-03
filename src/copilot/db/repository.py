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
        ticker=row.ticker,
        shares=row.shares,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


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
