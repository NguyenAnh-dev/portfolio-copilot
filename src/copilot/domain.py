"""Domain models shared by the repository, engine, and tools."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictInt,
    ValidationInfo,
    field_validator,
    model_validator,
)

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


def _parse_ticker(value: object, name: str = "ticker") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    ticker = value.strip()
    # Checked before uppercasing: "ß".upper() is "SS", which would pass the pattern.
    if not ticker.isascii():
        raise ValueError(f"{name} must contain only ASCII characters")
    ticker = ticker.upper()
    if not TICKER_PATTERN.fullmatch(ticker):
        raise ValueError(
            f"{name} must start with a letter and use only letters, '.' or '-' (1-10 characters)"
        )
    return ticker


def _positive_decimal(value: object, name: str) -> Decimal:
    """A finite Decimal > 0 from str, int or Decimal. Floats and bools are rejected."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{name} must be a string, integer, or Decimal, not a float or bool")
    if isinstance(value, str):
        text = value.strip()
        if not _DECIMAL_TEXT.fullmatch(text):
            raise ValueError(f"{name} must be plain decimal text such as '12' or '0.25'")
        number = Decimal(text)
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, Decimal):
        number = value
    else:
        raise ValueError(f"{name} must be a string, integer, or Decimal")

    if not number.is_finite():
        raise ValueError(f"{name} must be finite")
    if number <= 0:
        raise ValueError(f"{name} must be greater than 0")
    return number


class Holding(BaseModel):
    """A saved position. id, portfolio_id and the timestamps are None until persisted."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    id: StrictInt | None = None
    portfolio_id: StrictInt | None = None
    ticker: str
    shares: Decimal
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @field_validator("ticker", mode="before")
    @classmethod
    def _normalize_ticker(cls, value: object) -> str:
        return _parse_ticker(value)

    @field_validator("shares", mode="before")
    @classmethod
    def _validate_shares(cls, value: object) -> Decimal:
        shares = _positive_decimal(value, "shares")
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


class Trade(BaseModel):
    """One hypothetical reallocation trade: sell part of `sell_ticker`, buy `buy_ticker`.

    Exactly one amount is given: `shares` to sell, a `fraction` (0 < f <= 1) of the shares held
    when the trade is applied, or `dollars` of proceeds. Amounts accept str, int or Decimal (never
    a float), must be finite and > 0, and have no decimal-place limit. Whether the amount is held
    is decided by the engine, which knows the holdings.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sell_ticker: str
    buy_ticker: str
    shares: Decimal | None = None
    fraction: Decimal | None = None
    dollars: Decimal | None = None

    @field_validator("sell_ticker", "buy_ticker", mode="before")
    @classmethod
    def _normalize_tickers(cls, value: object, info: ValidationInfo) -> str:
        return _parse_ticker(value, info.field_name)

    @field_validator("shares", "fraction", "dollars", mode="before")
    @classmethod
    def _validate_amount(cls, value: object, info: ValidationInfo) -> Decimal | None:
        if value is None:
            return None
        amount = _positive_decimal(value, info.field_name)
        if info.field_name == "fraction" and amount > 1:
            raise ValueError("fraction must be at most 1")
        return amount

    @model_validator(mode="after")
    def _check_trade(self) -> "Trade":
        given = [n for n in ("shares", "fraction", "dollars") if getattr(self, n) is not None]
        if len(given) != 1:
            raise ValueError(
                f"exactly one of shares, fraction or dollars is required; got {given or 'none'}"
            )
        if self.sell_ticker == self.buy_ticker:
            raise ValueError(f"sell_ticker and buy_ticker are both {self.sell_ticker}")
        return self
