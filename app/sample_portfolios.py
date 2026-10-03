"""Placeholder sample portfolios for Task 1.4. UI-independent: no Streamlit import.

Task 2.2 replaces these with the full demo universe and sample portfolios.
"""

from dataclasses import dataclass

from copilot.db.protocol import HoldingsStorage
from copilot.domain import Holding


@dataclass(frozen=True)
class SamplePortfolio:
    label: str
    positions: tuple[tuple[str, str], ...]  # (ticker, shares as text)


DEMO_SAMPLE = SamplePortfolio(
    label="Fictional sample holdings; demo prices arrive in Task 2.2.",
    positions=(("EVCO.DEMO", "100"), ("IDX.DEMO", "50")),
)

LOCAL_SAMPLE = SamplePortfolio(
    label="Example holdings with illustrative share counts; no prices are fetched.",
    positions=(("AAPL", "10"), ("MSFT", "5")),
)


def sample_for_mode(app_mode: str) -> SamplePortfolio:
    """Demo mode gets fictional tickers only; local mode gets real symbols."""
    return DEMO_SAMPLE if app_mode == "demo" else LOCAL_SAMPLE


def replace_with_sample(storage: HoldingsStorage, app_mode: str) -> list[Holding]:
    """Atomically replace every saved holding with the mode's sample.

    On any error the storage keeps the complete original portfolio and the error propagates.
    """
    sample = [Holding(ticker=t, shares=s) for t, s in sample_for_mode(app_mode).positions]
    return storage.replace_holdings(sample)
