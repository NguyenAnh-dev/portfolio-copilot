"""Task 3.1: simple daily returns from consecutive XNYS sessions only (PLAN section 6, rule 1).

Every hand example uses prices chosen so that each expected return is a round number. Hand
examples are compared with abs=1e-6 (PLAN section 6, rule 8). The default raw `close` in
`make_series` is deliberately unrelated to `adj_close`, so any test fails if raw close is used.
"""

from datetime import date

import pandas as pd
import pytest

from copilot.engine.returns import session_returns
from copilot.market_data.provider import PriceSeries
from copilot.market_data.synthetic_provider import SyntheticProvider


def make_series(dates: list[str], adj_close: list[float], close: list[float] | None = None):
    if close is None:
        close = [500.0 + 13.0 * i for i in range(len(dates))]
    frame = pd.DataFrame(
        {"close": close, "adj_close": adj_close},
        index=pd.DatetimeIndex(dates),
    )
    return PriceSeries("TEST.DEMO", "synthetic-test", frame)


def assert_returns(result: pd.Series, expected: dict[str, float]) -> None:
    """The result has exactly these return dates, in order, with these values."""
    assert [ts.date() for ts in result.index] == [date.fromisoformat(d) for d in expected]
    assert list(result) == pytest.approx(list(expected.values()), abs=1e-6)


# --- Hand-computed cases --------------------------------------------------------------------


def test_consecutive_sessions_give_simple_returns_dated_at_the_later_session():
    # Mon 2025-03-03 .. Fri 2025-03-07, no gaps. r_t = P_t / P_prev - 1.
    series = make_series(
        ["2025-03-03", "2025-03-04", "2025-03-05", "2025-03-06", "2025-03-07"],
        [100.0, 102.0, 96.9, 100.776, 90.6984],
    )
    assert_returns(
        session_returns(series),
        {
            "2025-03-04": 0.02,  # 102 / 100 - 1
            "2025-03-05": -0.05,  # 96.9 / 102 - 1
            "2025-03-06": 0.04,  # 100.776 / 96.9 - 1
            "2025-03-07": -0.10,  # 90.6984 / 100.776 - 1
        },
    )


def test_zero_return_is_kept_not_treated_as_missing():
    # An unchanged price is a real 0.0 return on consecutive sessions, not a gap.
    series = make_series(["2025-03-03", "2025-03-04", "2025-03-05"], [100.0, 100.0, 102.0])
    assert_returns(
        session_returns(series),
        {
            "2025-03-04": 0.0,  # 100 / 100 - 1
            "2025-03-05": 0.02,  # 102 / 100 - 1
        },
    )


def test_missing_session_drops_the_spanning_return_instead_of_a_two_day_return():
    # Wed 2025-03-05 is an XNYS session with no bar.
    series = make_series(
        ["2025-03-03", "2025-03-04", "2025-03-06", "2025-03-07"],
        [100.0, 102.0, 100.776, 90.6984],
    )
    result = session_returns(series)
    assert_returns(
        result,
        {
            "2025-03-04": 0.02,  # 102 / 100 - 1
            # 2025-03-05 has no price; 2025-03-06 has no previous-session price. Both dropped.
            "2025-03-07": -0.10,  # 90.6984 / 100.776 - 1
        },
    )
    # The forbidden two-day return would be 100.776 / 102 - 1 = -0.012, dated 2025-03-06.
    assert pd.Timestamp("2025-03-06") not in result.index


def test_multi_session_gap_drops_one_return_and_returns_resume_afterwards():
    # Wed 03-05 and Thu 03-06 have no bar. Fri 03-07 follows a missing session, so it has no
    # return. Mon 03-10 follows Fri 03-07 directly, so its return is valid.
    series = make_series(
        ["2025-03-03", "2025-03-04", "2025-03-07", "2025-03-10"],
        [100.0, 102.0, 96.9, 100.776],
    )
    assert_returns(
        session_returns(series),
        {
            "2025-03-04": 0.02,  # 102 / 100 - 1
            # 2025-03-07 dropped: the previous session (2025-03-06) has no price.
            "2025-03-10": 0.04,  # 100.776 / 96.9 - 1
        },
    )


def test_holiday_and_weekend_are_not_gaps():
    # Thanksgiving Thu 2025-11-27 is not a session, so Wed 11-26 -> Fri 11-28 is consecutive.
    # Fri 11-28 -> Mon 12-01 spans a weekend and is also consecutive.
    series = make_series(
        ["2025-11-25", "2025-11-26", "2025-11-28", "2025-12-01"],
        [100.0, 102.0, 96.9, 100.776],
    )
    assert_returns(
        session_returns(series),
        {
            "2025-11-26": 0.02,  # 102 / 100 - 1
            "2025-11-28": -0.05,  # 96.9 / 102 - 1, across the holiday
            "2025-12-01": 0.04,  # 100.776 / 96.9 - 1, across the weekend
        },
    )


def test_returns_use_adjusted_close_not_raw_close():
    # A 2-for-1 split on Wed 2025-03-05: raw close halves, adjusted close does not jump.
    series = make_series(
        ["2025-03-03", "2025-03-04", "2025-03-05"],
        adj_close=[50.0, 51.0, 50.49],
        close=[100.0, 102.0, 50.49],
    )
    # Raw close would give 50.49 / 102 - 1 = -0.505 for the last return.
    assert_returns(
        session_returns(series),
        {
            "2025-03-04": 0.02,  # 51 / 50 - 1
            "2025-03-05": -0.01,  # 50.49 / 51 - 1
        },
    )


def test_returns_are_simple_not_log_returns():
    series = make_series(["2025-03-03", "2025-03-04"], [100.0, 102.0])
    # ln(102 / 100) = 0.0198026..., which must not be returned.
    assert_returns(session_returns(series), {"2025-03-04": 0.02})


# --- No usable pair of sessions -------------------------------------------------------------


@pytest.mark.parametrize(
    "dates, adj_close",
    [
        pytest.param(["2025-03-03"], [100.0], id="single-bar"),
        # Mon, Wed, Fri: every pair is separated by a missing session.
        pytest.param(
            ["2025-03-03", "2025-03-05", "2025-03-07"], [100.0, 102.0, 96.9], id="alternating"
        ),
    ],
)
def test_no_consecutive_pair_gives_an_empty_float_series_not_an_error(dates, adj_close):
    result = session_returns(make_series(dates, adj_close))
    assert len(result) == 0
    assert result.dtype == "float64"
    assert isinstance(result.index, pd.DatetimeIndex)


# --- Result shape and isolation -------------------------------------------------------------


def test_result_is_a_sorted_float_series_named_after_the_ticker():
    series = make_series(
        ["2025-03-03", "2025-03-04", "2025-03-05"],
        [100.0, 102.0, 96.9],
    )
    result = session_returns(series)
    assert isinstance(result, pd.Series)
    assert result.dtype == "float64"
    assert isinstance(result.index, pd.DatetimeIndex)
    assert result.index.tz is None
    assert result.index.is_monotonic_increasing
    assert result.index.is_unique
    assert result.name == "TEST.DEMO"


def test_changing_a_result_does_not_affect_later_calls():
    series = make_series(["2025-03-03", "2025-03-04", "2025-03-05"], [100.0, 102.0, 96.9])
    first = session_returns(series)
    first.iloc[0] = 999.0
    assert_returns(session_returns(series), {"2025-03-04": 0.02, "2025-03-05": -0.05})


# --- Larger cross-check against a gap-free oracle ---------------------------------------------


def test_removed_bars_drop_exactly_the_returns_that_touch_them():
    # 21 sessions, Mon 2025-03-03 .. Mon 2025-03-31, from the deterministic synthetic provider.
    full = SyntheticProvider().get_series("EVCO.DEMO", date(2025, 3, 3), date(2025, 3, 31))
    frame = full.to_frame()
    assert len(frame) == 21

    # Remove the bars on 03-12 and 03-20 (isolated) and on 03-25 and 03-26 (adjacent).
    removed = pd.to_datetime(["2025-03-12", "2025-03-20", "2025-03-25", "2025-03-26"])
    gappy = PriceSeries("EVCO.DEMO", full.source, frame.drop(index=removed))

    # A return survives only if its own bar and the previous session's bar both exist.
    # Of the 20 candidates (03-04 .. 03-31), these 7 are lost:
    #   03-12, 03-20, 03-25, 03-26 (no bar) and 03-13, 03-21, 03-27 (previous session has no bar).
    expected_dates = [
        "2025-03-04",
        "2025-03-05",
        "2025-03-06",
        "2025-03-07",
        "2025-03-10",
        "2025-03-11",
        "2025-03-14",
        "2025-03-17",
        "2025-03-18",
        "2025-03-19",
        "2025-03-24",
        "2025-03-28",
        "2025-03-31",
    ]
    assert len(expected_dates) == 13  # 20 - 7

    result = session_returns(gappy)
    assert [ts.date() for ts in result.index] == [date.fromisoformat(d) for d in expected_dates]

    # Oracle: on the complete series every pair is genuinely consecutive, so plain pct_change
    # gives the true one-session returns. Each surviving return must equal the true one.
    oracle = frame["adj_close"].pct_change()
    assert list(result) == pytest.approx(
        list(oracle.loc[pd.to_datetime(expected_dates)]), rel=1e-9, abs=1e-12
    )
