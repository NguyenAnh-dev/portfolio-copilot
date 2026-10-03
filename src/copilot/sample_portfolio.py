"""Illustrative starter holdings for the "load sample portfolio" action.

These are share counts only, not market data. The demo tickers are the fictional examples
named in docs/PLAN.md; the demo universe itself is defined later (Task 2.2).
"""

from typing import Literal

from copilot.domain import Holding

_LOCAL_SAMPLE = (
    Holding(ticker="TSLA", shares="100"),
    Holding(ticker="AAPL", shares="20"),
    Holding(ticker="MSFT", shares="10"),
    Holding(ticker="SPY", shares="15"),
)

_DEMO_SAMPLE = (
    Holding(ticker="EVCO.DEMO", shares="100"),
    Holding(ticker="IDX.DEMO", shares="20"),
)


def sample_holdings(app_mode: Literal["local", "demo"]) -> tuple[Holding, ...]:
    """A concentrated starter portfolio for the given mode."""
    return _DEMO_SAMPLE if app_mode == "demo" else _LOCAL_SAMPLE
