"""The holdings-store interface shared by the SQLite repository and the session store."""

from typing import Protocol, runtime_checkable

from copilot.domain import Holding, HoldingRecord


class DuplicateTickerError(ValueError):
    """The ticker is already held in this portfolio."""


class HoldingNotFoundError(LookupError):
    """No holding has the given id."""


@runtime_checkable
class HoldingsStore(Protocol):
    """CRUD for the single portfolio's holdings. Tickers are unique within the portfolio."""

    def list_holdings(self) -> list[HoldingRecord]:
        """All holdings, ordered by ticker."""
        ...

    def add_holding(self, holding: Holding) -> HoldingRecord:
        """Store a new holding. Raises DuplicateTickerError if the ticker is already held."""
        ...

    def update_holding(self, holding_id: int, holding: Holding) -> HoldingRecord:
        """Replace the ticker and shares of an existing holding.

        Raises HoldingNotFoundError for an unknown id and DuplicateTickerError if the new
        ticker belongs to a different holding.
        """
        ...

    def delete_holding(self, holding_id: int) -> None:
        """Remove a holding. Raises HoldingNotFoundError for an unknown id."""
        ...
