<<<<<<< HEAD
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
=======
"""Domain models shared by the repository, engine, and tools."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, StrictInt, field_validator

TICKER_PATTERN = re.compile(r"^[A-Z][A-Z.\-]{0,9}$")
MAX_SHARE_DECIMALS = 6
_DECIMAL_TEXT = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")


def _significant_decimal_places(value: Decimal) -> int:
    """Decimal places needed to represent a finite value exactly.

    Works on the digit tuple, so it never rounds and does not depend on the active
    decimal context (unlike Decimal.normalize()). Trailing zeros are not significant.
    """
    _, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or exponent >= 0:
        return 0
    places = -exponent
    for digit in reversed(digits):
        if digit != 0 or places == 0:
            break
        places -= 1
    return places


class Holding(BaseModel):
    """A saved position. id, portfolio_id and the timestamps are None until persisted."""

    model_config = ConfigDict(validate_assignment=True)

    id: StrictInt | None = None
    portfolio_id: StrictInt | None = None
    ticker: str
    shares: Decimal
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("ticker must be a string")
        ticker = value.strip().upper()
        if not TICKER_PATTERN.fullmatch(ticker):
            raise ValueError(
                "ticker must start with a letter and use only letters, '.' or '-' (1-10 characters)"
            )
        return ticker

    @field_validator("shares", mode="before")
    @classmethod
    def _validate_shares(cls, value: object) -> Decimal:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError("shares must be a string, integer, or Decimal, not a float or bool")
        if isinstance(value, str):
            text = value.strip()
            if not _DECIMAL_TEXT.fullmatch(text):
                raise ValueError("shares must be plain decimal text such as '12' or '0.25'")
            shares = Decimal(text)
        elif isinstance(value, int):
            shares = Decimal(value)
        elif isinstance(value, Decimal):
            shares = value
        else:
            raise ValueError("shares must be a string, integer, or Decimal")

        if not shares.is_finite():
            raise ValueError("shares must be finite")
        if shares <= 0:
            raise ValueError("shares must be greater than 0")
        # Judged by value, so '1.5000000' passes (nothing is rounded) and the stored
        # Decimal keeps the user's original text.
        if _significant_decimal_places(shares) > MAX_SHARE_DECIMALS:
            raise ValueError(f"shares may have at most {MAX_SHARE_DECIMALS} decimal places")
        return shares

    @field_validator("created_at", "updated_at")
    @classmethod
    def _require_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware (UTC)")
        return value.astimezone(UTC)
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
