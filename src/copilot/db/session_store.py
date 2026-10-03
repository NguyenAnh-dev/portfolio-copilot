<<<<<<< HEAD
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
=======
"""In-memory holdings storage for demo mode: one instance holds one visitor's holdings."""

from datetime import UTC, datetime

from copilot.db.protocol import (
    DuplicateTickerError,
    HoldingNotFoundError,
    require_strict_id,
    revalidated,
    validated_replacement,
)
from copilot.domain import Holding

SESSION_PORTFOLIO_ID = 1


class SessionHoldingsStore:
    """Holdings kept only on this object, so a demo visitor never touches saved data.

    Holds no module-level state and writes no files or caches; the caller decides how long an
    instance lives (the UI keeps one per browser session). Mirrors HoldingsRepository's rules.
    """

    def __init__(self) -> None:
        self._holdings: dict[int, Holding] = {}
        self._next_id = 1

    def list_holdings(self) -> list[Holding]:
        return [h.model_copy() for h in sorted(self._holdings.values(), key=lambda h: h.ticker)]

    def add_holding(self, holding: Holding) -> Holding:
        """Save a new holding; any id and timestamps on the input are ignored."""
        checked = revalidated(holding)
        self._require_ticker_free(checked.ticker)
        now = datetime.now(UTC)
        saved = Holding(
            id=self._next_id,
            portfolio_id=SESSION_PORTFOLIO_ID,
            ticker=checked.ticker,
            shares=checked.shares,
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
            created_at=now,
            updated_at=now,
        )
        self._next_id += 1
<<<<<<< HEAD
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
=======
        self._holdings[saved.id] = saved
        return saved.model_copy()

    def update_holding(self, holding: Holding) -> Holding:
        """Save new ticker and shares for the holding with the same id."""
        if holding.id is None:
            raise ValueError("holding must have an id to be updated")
        holding_id = require_strict_id(holding.id)
        checked = revalidated(holding)
        current = self._holdings.get(holding_id)
        if current is None:
            raise HoldingNotFoundError(f"no holding with id {holding_id}")
        self._require_ticker_free(checked.ticker, ignoring=holding_id)
        updated = current.model_copy(
            update={
                "ticker": checked.ticker,
                "shares": checked.shares,
                "updated_at": datetime.now(UTC),
            }
        )
        self._holdings[holding_id] = updated
        return updated.model_copy()

    def delete_holding(self, holding_id: int) -> None:
        require_strict_id(holding_id)
        if holding_id not in self._holdings:
            raise HoldingNotFoundError(f"no holding with id {holding_id}")
        del self._holdings[holding_id]

    def replace_holdings(self, new_holdings: list[Holding]) -> list[Holding]:
        """Swap every holding for new_holdings; state changes only after all of them are built."""
        checked = validated_replacement(new_holdings)
        now = datetime.now(UTC)
        next_id = self._next_id
        replacement: dict[int, Holding] = {}
        for h in checked:
            replacement[next_id] = Holding(
                id=next_id,
                portfolio_id=SESSION_PORTFOLIO_ID,
                ticker=h.ticker,
                shares=h.shares,
                created_at=now,
                updated_at=now,
            )
            next_id += 1
        self._holdings = replacement
        self._next_id = next_id
        return [h.model_copy() for h in sorted(replacement.values(), key=lambda h: h.ticker)]

    def _require_ticker_free(self, ticker: str, ignoring: int | None = None) -> None:
        for other in self._holdings.values():
            if other.ticker == ticker and other.id != ignoring:
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
                raise DuplicateTickerError(f"{ticker} is already in the portfolio")
