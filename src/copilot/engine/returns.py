"""Simple daily returns across consecutive XNYS sessions only (PLAN section 6, rule 1)."""

import pandas as pd

from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries


def session_returns(series: PriceSeries) -> pd.Series:
    """Simple adjusted-close returns, r_t = P_t / P_prev - 1, dated at the later session.

    A return exists only when `prev` is the immediately preceding XNYS session and the series
    has a bar on both sessions. A session with no bar drops the return into it and the return
    out of it, so a multi-session move is never reported as a one-day return. No price is ever
    estimated or carried over from another session. When no consecutive pair exists, the result
    is empty.
    """
    adj_close = series.to_frame()["adj_close"]
    sessions = pd.DatetimeIndex(consecutive_sessions(series.first_date, series.last_date))
    # Reindexing to every session turns a missing bar into NaN, never into a made-up price.
    on_sessions = adj_close.reindex(sessions)
    returns = on_sessions / on_sessions.shift(1) - 1.0
    returns = returns.dropna()
    returns.name = series.ticker
    return returns.astype("float64")
