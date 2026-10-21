"""Argument schemas for the four read-only tools (PLAN section 7, tool table).

Each tool's arguments are a Pydantic model that forbids unknown keys, so a misspelled or extra
argument is an error and never silently ignored. `model_json_schema()` of each model is the
`input_schema` given to the model.

JSON numbers. A model writes `0.5` as a JSON number, which Python reads as a float, and the domain
`Trade` refuses floats on purpose. The conversion belongs at this boundary and goes through the
shortest text of the float (`repr`), so `0.5` becomes exactly `Decimal("0.5")`, never the binary
expansion `Decimal(0.5)` would expose for other values. Booleans, non-finite floats and everything
else reach the model's own validation unchanged.

`lookback` defaults to "3y", the Risk tab's default.
"""

import math
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from copilot.domain import Trade, _parse_ticker

Lookback = Literal["1y", "3y", "5y"]
LOOKBACK_YEARS: dict[str, int] = {"1y": 1, "3y": 3, "5y": 5}


def _amount(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("an amount must be a number, not a boolean")
    if isinstance(value, float) and math.isfinite(value):
        return Decimal(repr(value))
    return value


Amount = Annotated[Decimal, BeforeValidator(_amount)]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GetPortfolioSummaryArgs(_Args):
    """No arguments."""


class AnalyzePortfolioRiskArgs(_Args):
    lookback: Lookback = Field("3y", description="History to analyze: 1y, 3y or 5y.")


class CompareWithBenchmarkArgs(_Args):
    lookback: Lookback = Field("3y", description="History to analyze: 1y, 3y or 5y.")
    benchmark: str | None = Field(
        None, description="Benchmark ticker; omit to use the portfolio's own benchmark."
    )

    @field_validator("benchmark", mode="before")
    @classmethod
    def _benchmark(cls, value: object) -> str | None:
        return None if value is None else _parse_ticker(value, "benchmark")


class TradeArgs(_Args):
    """Sell part of `sell_ticker` and buy `buy_ticker` with the proceeds. Give exactly one of
    `shares`, `fraction` or `dollars`."""

    sell_ticker: str
    buy_ticker: str
    shares: Amount | None = Field(None, description="Number of shares to sell (> 0).")
    fraction: Amount | None = Field(
        None, description="Fraction of the shares held to sell, greater than 0 and at most 1."
    )
    dollars: Amount | None = Field(None, description="Dollar proceeds to sell (> 0).")

    @model_validator(mode="after")
    def _is_a_trade(self) -> "TradeArgs":
        self.to_trade()
        return self

    def to_trade(self) -> Trade:
        """The domain `Trade`, which holds the amount rules. Raises ValueError with its message."""
        try:
            return Trade(
                sell_ticker=self.sell_ticker,
                buy_ticker=self.buy_ticker,
                shares=self.shares,
                fraction=self.fraction,
                dollars=self.dollars,
            )
        except ValidationError as exc:
            raise ValueError(
                "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
            ) from exc


class SimulateReallocationArgs(_Args):
    trades: list[TradeArgs] = Field(
        min_length=1, description="Trades applied in order to an in-memory copy of the holdings."
    )
    lookback: Lookback = Field("3y", description="History to analyze: 1y, 3y or 5y.")
