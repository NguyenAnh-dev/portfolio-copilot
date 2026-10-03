"""In-memory holdings store for demo mode: one instance per browser session."""

from collections.abc import Callable
from datetime import datetime

from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError
from copilot.domain import Holding, HoldingRecord, utc_now


class SessionHoldingsStore:
    """Holdings kept only on this instance, so separate instances never share data."""

    def __init__(self, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._clock = clock
        self._records: dict[int, HoldingRecord] = {}
        self._next_id = 1

    def list_holdings(self) -> list[HoldingRecord]:
        return sorted(self._records.values(), key=lambda record: record.ticker)

    def add_holding(self, holding: Holding) -> HoldingRecord:
        holding = Holding(ticker=holding.ticker, shares=holding.shares)
        self._require_ticker_free(holding.ticker, except_id=None)
        now = self._clock()
        record = HoldingRecord(
            id=self._next_id,
            ticker=holding.ticker,
            shares=holding.shares,
            created_at=now,
            updated_at=now,
        )
        self._next_id += 1
        self._records[record.id] = record
        return record

    def update_holding(self, holding_id: int, holding: Holding) -> HoldingRecord:
        holding = Holding(ticker=holding.ticker, shares=holding.shares)
        existing = self._get(holding_id)
        self._require_ticker_free(holding.ticker, except_id=holding_id)
        record = HoldingRecord(
            id=holding_id,
            ticker=holding.ticker,
            shares=holding.shares,
            created_at=existing.created_at,
            updated_at=self._clock(),
        )
        self._records[holding_id] = record
        return record

    def delete_holding(self, holding_id: int) -> None:
        self._get(holding_id)
        del self._records[holding_id]

    def _get(self, holding_id: int) -> HoldingRecord:
        try:
            return self._records[holding_id]
        except KeyError:
            raise HoldingNotFoundError(f"No holding with id {holding_id}") from None

    def _require_ticker_free(self, ticker: str, *, except_id: int | None) -> None:
        for record in self._records.values():
            if record.ticker == ticker and record.id != except_id:
                raise DuplicateTickerError(f"{ticker} is already in the portfolio")
