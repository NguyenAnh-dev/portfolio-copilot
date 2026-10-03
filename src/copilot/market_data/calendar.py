"""XNYS trading-calendar helpers. Session dates are plain `datetime.date` labels.

Supported range: the calendar is built from 2000-01-01 (`CALENDAR_START`) through about one
year after the process first loads it, as `exchange_calendars` defines its end date. Dates
outside that range raise `ValueError` instead of being guessed. The lower bound also limits
`PriceSeries`, which rejects bars dated before the first supported session. Extending the
range backward means changing `CALENDAR_START`.
"""

from datetime import UTC, date, datetime
from functools import cache

import exchange_calendars as xc
import pandas as pd

CALENDAR_NAME = "XNYS"
CALENDAR_START = "2000-01-01"


@cache
def _calendar() -> xc.ExchangeCalendar:
    return xc.get_calendar(CALENDAR_NAME, start=CALENDAR_START)


def consecutive_sessions(start: date, end: date) -> tuple[date, ...]:
    """Every XNYS session from `start` to `end` inclusive, in order.

    Weekends and exchange holidays are not sessions, so they never count as missing data.
    """
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    cal = _calendar()
    first, last = cal.first_session.date(), cal.last_session.date()
    if start < first or end > last:
        raise ValueError(f"{start}..{end} is outside the supported calendar range {first}..{last}")
    sessions = cal.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    return tuple(ts.date() for ts in sessions)


def latest_completed_session(now: datetime | None = None) -> date:
    """The latest XNYS session whose close is at or before `now`.

    `now` must be timezone-aware; it defaults to the current UTC time. Early closes use the
    exchange's actual close time. Before today's close this returns the previous session.
    """
    if now is None:
        now = datetime.now(UTC)
    if now.tzinfo is None or now.tzinfo.utcoffset(now) is None:
        raise ValueError("now must be timezone-aware")
    moment = pd.Timestamp(now).tz_convert("UTC")
    cal = _calendar()
    if moment < cal.first_minute or moment > cal.last_minute:
        raise ValueError(f"{moment} is outside the supported calendar range")
    closes = cal.closes
    position = closes.searchsorted(moment, side="right") - 1
    if position < 0:
        raise ValueError(f"No completed session at or before {moment}")
    return closes.index[position].date()
