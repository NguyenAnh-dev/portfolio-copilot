"""The storage interface for saved holdings, shared by every backend."""

from typing import Protocol

from copilot.domain import Holding


class DuplicateTickerError(ValueError):
    """The ticker is already held in this portfolio."""


class HoldingNotFoundError(LookupError):
    """No saved holding has the requested id."""


class HoldingsStorage(Protocol):
    """What the app and tools may rely on, whether holdings live in SQLite or in a session."""

    def list_holdings(self) -> list[Holding]: ...

    def add_holding(self, holding: Holding) -> Holding: ...

    def update_holding(self, holding: Holding) -> Holding: ...

    def delete_holding(self, holding_id: int) -> None: ...

    def replace_holdings(self, new_holdings: list[Holding]) -> list[Holding]:
        """Atomically swap every saved holding for new_holdings.

        All-or-nothing: on any error the previous holdings stay exactly as they were.
        """
        ...


def validated_replacement(new_holdings: list[Holding]) -> list[Holding]:
    """Re-validate every incoming holding and reject repeated tickers before anything is written."""
    checked = [revalidated(h) for h in new_holdings]
    seen: set[str] = set()
    for holding in checked:
        if holding.ticker in seen:
            raise DuplicateTickerError(f"{holding.ticker} appears more than once")
        seen.add(holding.ticker)
    return checked


def require_strict_id(value: object) -> int:
    """Accept only a real int, matching Holding.id (StrictInt); bool, str, float are rejected.

    Without this, True would compare equal to 1 and silently address holding 1.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"holding id must be an int, not {type(value).__name__}")
    return value


def revalidated(holding: Holding) -> Holding:
    """Re-run Holding's validation and normalization on its current field values.

    model_copy(update=...) and model_construct() skip validation, so an instance can hold an
    un-normalized ticker or invalid shares; nothing reaches storage unchecked.
    """
    return Holding(ticker=holding.ticker, shares=holding.shares)
