"""Sample portfolios for the holdings editor. UI-independent: no Streamlit import.

Demo mode uses the synthetic demo universe's concentrated sample from the core package.
"""

from copilot.db.protocol import HoldingsStorage
from copilot.domain import Holding
from copilot.market_data.synthetic_provider import CONCENTRATED_SAMPLE, SamplePortfolio

DEMO_SAMPLE = CONCENTRATED_SAMPLE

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
