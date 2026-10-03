from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from copilot.market_data.calendar import consecutive_sessions, latest_completed_session


def test_holiday_is_not_a_session():
    # Thursday 2025-11-27 is Thanksgiving; the weekend follows the Friday session.
    sessions = consecutive_sessions(date(2025, 11, 24), date(2025, 12, 1))
    assert sessions == (
        date(2025, 11, 24),
        date(2025, 11, 25),
        date(2025, 11, 26),
        date(2025, 11, 28),
        date(2025, 12, 1),
    )


def test_weekend_and_holiday_endpoints_are_allowed():
    # Range starts on a Saturday and ends on Independence Day observed (Friday 2026-07-03).
    sessions = consecutive_sessions(date(2026, 6, 27), date(2026, 7, 3))
    assert sessions == (
        date(2026, 6, 29),
        date(2026, 6, 30),
        date(2026, 7, 1),
        date(2026, 7, 2),
    )


def test_single_day_range():
    assert consecutive_sessions(date(2025, 11, 26), date(2025, 11, 26)) == (date(2025, 11, 26),)
    assert consecutive_sessions(date(2025, 11, 27), date(2025, 11, 27)) == ()


def test_start_after_end_is_rejected():
    with pytest.raises(ValueError, match="after end"):
        consecutive_sessions(date(2025, 11, 28), date(2025, 11, 26))


def test_range_outside_calendar_is_rejected():
    with pytest.raises(ValueError, match="outside the supported calendar range"):
        consecutive_sessions(date(1990, 1, 2), date(1990, 1, 5))


# 2025-11-26 (Wednesday) is a normal day: closes 16:00 New York = 21:00 UTC.
def test_before_close_returns_previous_session():
    now = datetime(2025, 11, 26, 20, 59, tzinfo=UTC)
    assert latest_completed_session(now) == date(2025, 11, 25)


def test_at_and_after_close_returns_today():
    assert latest_completed_session(datetime(2025, 11, 26, 21, 0, tzinfo=UTC)) == date(2025, 11, 26)
    assert latest_completed_session(datetime(2025, 11, 26, 23, 0, tzinfo=UTC)) == date(2025, 11, 26)


def test_before_open_returns_previous_session():
    assert latest_completed_session(datetime(2025, 11, 26, 9, 0, tzinfo=UTC)) == date(2025, 11, 25)


def test_holiday_returns_last_session_before_it():
    # Thanksgiving: nothing closes on the 27th, so the 26th is still the latest.
    assert latest_completed_session(datetime(2025, 11, 27, 22, 0, tzinfo=UTC)) == date(2025, 11, 26)


def test_weekend_returns_friday():
    assert latest_completed_session(datetime(2025, 11, 30, 15, 0, tzinfo=UTC)) == date(2025, 11, 28)


def test_early_close_uses_actual_close_time():
    # 2025-11-28 closes at 13:00 New York = 18:00 UTC.
    assert latest_completed_session(datetime(2025, 11, 28, 17, 59, tzinfo=UTC)) == date(
        2025, 11, 26
    )
    assert latest_completed_session(datetime(2025, 11, 28, 18, 0, tzinfo=UTC)) == date(2025, 11, 28)


def test_other_timezones_are_converted():
    new_york = timezone(timedelta(hours=-5))  # EST in late November
    assert latest_completed_session(datetime(2025, 11, 26, 15, 59, tzinfo=new_york)) == date(
        2025, 11, 25
    )
    assert latest_completed_session(datetime(2025, 11, 26, 16, 0, tzinfo=new_york)) == date(
        2025, 11, 26
    )


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        latest_completed_session(datetime(2025, 11, 26, 21, 0))


def test_now_outside_calendar_is_rejected():
    with pytest.raises(ValueError, match="outside the supported calendar range"):
        latest_completed_session(datetime(1990, 1, 5, tzinfo=UTC))
