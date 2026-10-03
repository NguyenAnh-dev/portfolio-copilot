"""Domain models shared across the core package."""

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

TICKER_PATTERN = re.compile(r"[A-Z][A-Z.\-]{0,9}")
MAX_SHARE_DECIMALS = 6


def _decimal_places_over(value: Decimal, limit: int) -> bool:
    """True if the exact value needs more than `limit` decimal places.

    Works on the digit tuple, so trailing zeros do not count and no rounding is involved.
    """
    _, digits, exponent = value.as_tuple()
    digits_list = list(digits)
    while exponent < -limit and digits_list and digits_list[-1] == 0:
        digits_list.pop()
        exponent += 1
    return exponent < -limit


class Holding(BaseModel):
    """A position in one ticker. The ticker is normalized and the share count is exact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticker: str
    shares: Decimal

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker must be a string")
        cleaned = value.strip()
        if not cleaned.isascii():
            raise ValueError("ticker must contain only ASCII characters")
        cleaned = cleaned.upper()
        if not TICKER_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "ticker must start with a letter and use 1-10 letters, dots, or hyphens"
            )
        return cleaned

    @field_validator("shares", mode="before")
    @classmethod
    def _parse_shares(cls, value: Any) -> Decimal:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError("shares must be a Decimal, int, or numeric string, not a float")
        if not isinstance(value, Decimal | int | str):
            raise ValueError("shares must be a Decimal, int, or numeric string")
        try:
            shares = Decimal(value.strip() if isinstance(value, str) else value)
        except InvalidOperation:
            raise ValueError("shares must be a number") from None
        if not shares.is_finite():
            raise ValueError("shares must be a finite number")
        if shares <= 0:
            raise ValueError("shares must be greater than 0")
        if _decimal_places_over(shares, MAX_SHARE_DECIMALS):
            raise ValueError(f"shares can have at most {MAX_SHARE_DECIMALS} decimal places")
        return shares


def utc_now() -> datetime:
    return datetime.now(UTC)


class HoldingRecord(Holding):
    """A stored holding: the validated position plus its store-assigned id and UTC timestamps."""

    id: int
    created_at: datetime
    updated_at: datetime
