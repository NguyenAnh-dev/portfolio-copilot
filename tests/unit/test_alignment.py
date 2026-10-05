"""Task 3.2 (stage 1): alignment, coverage, risk window vs continuous performance window, and the
common completed valuation session (PLAN section 6, rules 2-5 and the edge-case rules).

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* `S` is the list of XNYS sessions of 2024 (S[0] = Tue 2024-01-02, 252 sessions). Tests refer to
  sessions by position, so "S[40]" is the 41st session. Holidays are never in `S`, so they can
  never look like gaps.
* A synthetic ticker's simple return on session S[k] is `RATE[ticker] * k` (A: k / 10,000,
  B: k / 20,000, C: k / 50,000). The return depends on the date, so a one-session misalignment
  or a two-day return changes the value. Prices are built by compounding those returns from 100.
* A "missing" bar is left out of the series; the price path still continues, so the surviving
  prices are unchanged. Raw `close` is deliberately unrelated to `adj_close`.
* A bar missing on S[m] removes the returns dated S[m] (no price) and S[m+1] (no previous price).
* Hand-computed returns use abs=1e-6 (PLAN section 6, rule 8). Counts and dates are exact.

Approved contract these tests encode (user clarification, 2026-10-05)
----------------------------------------------------------------------
* `start` and `end` are inclusive calendar dates. `start` moves forward to the first XNYS session
  in the interval and `end` moves backward to the last. The first session is the base price;
  returns dated before or on it are excluded. An interval with no session is a ValueError.
* Risk window: first and last date of the retained common returns; its size is the number of
  common return observations (gaps excluded). Minimum 60, else `InsufficientHistory` (also for 0).
* Performance window: the latest run of consecutive sessions ending at the normalized `end` in
  which every ticker has a price. `start` is its first session (the base, V_0 = 1); its size is
  price sessions, minimum 60 (so 59 returns is enough). The two minimums are independent.
* The requested end is never moved inside these functions. A ticker with no bar at the end loses
  that return in `align()` (earlier common returns are kept) and makes performance unavailable.
* Coverage uses one shared denominator. Let B be the later of the first requested session and the
  latest first-available price date among the tickers. Candidate returns are the sessions strictly
  after B through the end. Per ticker: valid_returns = candidates with both consecutive prices;
  missing_returns = candidates - valid_returns; DATA_QUALITY only when missing / candidates is
  strictly above 2%. Missing return dates are counted once (adjacent gaps overlap, a missing final
  bar removes one in-window return). The common observation count is reported separately.
* Each function explains its own result: `performance_window` reports its own
  WINDOW_SHORTENED, whether or not `align` would succeed.
* Valuation age is counted in XNYS sessions from the latest completed session (age 0). Age 0: no
  warning. Ages 1-5: VALUATION_SESSION_FALLBACK. Age 6+ or no common session: DataUnavailable.
"""

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from copilot.engine.alignment import (
    DataUnavailable,
    InsufficientHistory,
    align,
    performance_window,
    valuation_session,
)
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries

S = consecutive_sessions(date(2024, 1, 2), date(2024, 12, 31))
A, B, C = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO"
RATE = {A: 1e-4, B: 5e-5, C: 2e-5}


def day(k: int) -> str:
    return S[k].isoformat()


def make_series(ticker: str, first: int, last: int, missing: tuple[int, ...] = ()) -> PriceSeries:
    """Bars on S[first..last] except the positions in `missing`; return at S[k] is RATE * k."""
    price = 100.0
    dates, adj_close = [], []
    for k in range(first, last + 1):
        if k > first:
            price *= 1.0 + RATE[ticker] * k
        if k not in missing:
            dates.append(pd.Timestamp(S[k]))
            adj_close.append(price)
    close = [500.0 + 13.0 * i for i in range(len(dates))]
    frame = pd.DataFrame({"close": close, "adj_close": adj_close}, index=pd.DatetimeIndex(dates))
    return PriceSeries(ticker, "synthetic-test", frame)


def assert_returns(frame: pd.DataFrame, tickers: list[str], positions) -> None:
    """The frame has exactly these columns and session dates, and RATE * k at each date."""
    positions = list(positions)
    assert list(frame.columns) == tickers
    assert [ts.date() for ts in frame.index] == [S[k] for k in positions]
    for ticker in tickers:
        expected = [RATE[ticker] * k for k in positions]
        assert list(frame[ticker]) == pytest.approx(expected, abs=1e-6)


def codes(result) -> list[str]:
    return sorted(w.code for w in result.warnings)


def message(result, code: str) -> str:
    matches = [w.message for w in result.warnings if w.code == code]
    assert len(matches) == 1, f"expected exactly one {code} warning, got {codes(result)}"
    return matches[0]


def coverage(result) -> dict[str, tuple[int, int]]:
    """ticker -> (valid_returns, missing_returns)."""
    return {c.ticker: (c.valid_returns, c.missing_returns) for c in result.coverage}


# --- align: complete data ---------------------------------------------------------------------


def test_complete_data_gives_every_return_and_no_warnings():
    # S[0..70] for both tickers: 71 prices -> returns on S[1]..S[70] = 70 observations.
    # The span includes Presidents' Day and Good Friday, which are not sessions and not gaps.
    assert date(2024, 3, 29) not in S
    series = [make_series(A, 0, 70), make_series(B, 0, 70)]

    result = align(series, S[0], S[70])

    assert_returns(result.returns, [A, B], range(1, 71))
    assert result.returns.dtypes.eq("float64").all()
    assert result.risk_window.start == S[1]  # 2024-01-03
    assert result.risk_window.end == S[70]  # 2024-04-12
    assert result.risk_window.observations == 70
    assert coverage(result) == {A: (70, 0), B: (70, 0)}
    assert result.warnings == ()


def test_complete_data_gives_a_performance_window_over_the_whole_range():
    series = [make_series(A, 0, 70), make_series(B, 0, 70)]

    perf = performance_window(series, S[0], S[70])

    # Prices on S[0]..S[70] = 71 sessions; V_0 sits on the first one.
    assert perf.window.start == S[0]  # 2024-01-02
    assert perf.window.end == S[70]  # 2024-04-12
    assert perf.window.sessions == 71
    assert_returns(perf.returns, [A, B], range(1, 71))
    assert perf.warnings == ()


def test_columns_follow_the_order_of_the_input_series():
    series = [make_series(B, 0, 70), make_series(A, 0, 70)]
    result = align(series, S[0], S[70])
    assert_returns(result.returns, [B, A], range(1, 71))
    assert [c.ticker for c in result.coverage] == [B, A]


def test_series_longer_than_the_window_is_trimmed_to_the_requested_start():
    # Prices exist from S[0], but the window starts at S[10]: S[10] is the base price, so the
    # first return is S[11]. Returns on S[11]..S[80] = 70 observations; the return on S[10] and
    # everything before it is outside the window.
    series = [make_series(A, 0, 80), make_series(B, 0, 80)]

    result = align(series, S[10], S[80])

    assert_returns(result.returns, [A, B], range(11, 81))
    assert result.risk_window.start == S[11]
    assert result.risk_window.observations == 70
    assert result.warnings == ()
    perf = performance_window(series, S[10], S[80])
    assert (perf.window.start, perf.window.end, perf.window.sessions) == (S[10], S[80], 71)


def test_a_start_date_that_is_not_a_session_uses_the_next_session_as_the_base():
    # Sun 2023-12-31 and the 2024-01-01 holiday are not sessions, so the first session is S[0].
    series = [make_series(A, 0, 70), make_series(B, 0, 70)]
    result = align(series, date(2023, 12, 31), S[70])
    assert_returns(result.returns, [A, B], range(1, 71))
    assert result.risk_window.start == S[1]
    perf = performance_window(series, date(2023, 12, 31), S[70])
    assert perf.window.start == S[0]


def test_a_missing_bar_on_the_starting_session_is_a_gap_not_shortened_history():
    # Both histories begin at S[0], before the window S[10]..S[80]. B has no bar on S[10] itself.
    # The coverage base is S[10] (the later of the first requested session and the latest first
    # price date, S[0]), so the candidates are S[11]..S[80] = 70. B has no return on S[11] (its
    # previous-session price is missing): valid = 70 - 1 = 69, missing 1. A is complete: (70, 0).
    # Common returns S[12]..S[80] = 69. B's history began before the window, so the window is not
    # shortened. If the base moved to the first common price, B would wrongly show no missing.
    # Performance: every ticker is priced on S[11]..S[80] = 70 sessions, starting at S[11].
    series = [make_series(A, 0, 80), make_series(B, 0, 80, missing=(10,))]

    result = align(series, S[10], S[80])
    assert_returns(result.returns, [A, B], range(12, 81))
    assert result.risk_window.start == S[12]
    assert result.risk_window.observations == 69
    assert coverage(result) == {A: (70, 0), B: (69, 1)}
    assert codes(result) == ["DROPPED_OBSERVATIONS"]  # 1 / 70 = 1.4%; no WINDOW_SHORTENED
    assert B in message(result, "DROPPED_OBSERVATIONS")

    perf = performance_window(series, S[10], S[80])
    assert perf.window.start == S[11]
    assert perf.window.end == S[80]
    assert perf.window.sessions == 70
    assert_returns(perf.returns, [A, B], range(12, 81))
    assert codes(perf) == ["PERFORMANCE_SUBWINDOW"]  # the gap is reported, history not shortened
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert B in text and day(10) in text


@pytest.mark.parametrize(
    "end_date, end_position",
    [
        # Sun 2024-04-14 -> the last session on or before it is Fri 2024-04-12 = S[70].
        pytest.param(date(2024, 4, 14), 70, id="weekend-end"),
        # Fri 2024-03-29 is Good Friday (a holiday) -> Thu 2024-03-28 = S[60]. Moving forward
        # instead would wrongly give Mon 2024-04-01 = S[61].
        pytest.param(date(2024, 3, 29), 60, id="holiday-end"),
    ],
)
def test_an_end_date_that_is_not_a_session_moves_back_to_the_last_session(end_date, end_position):
    # The series run to S[80], so later bars exist and must be ignored. Returns S[1]..S[end] =
    # end_position observations; the performance window S[0]..S[end] has end_position + 1 sessions.
    series = [make_series(A, 0, 80), make_series(B, 0, 80)]

    result = align(series, S[0], end_date)
    assert_returns(result.returns, [A, B], range(1, end_position + 1))
    assert result.risk_window.end == S[end_position]
    assert result.risk_window.observations == end_position
    assert result.warnings == ()

    perf = performance_window(series, S[0], end_date)
    assert perf.window.start == S[0]
    assert perf.window.end == S[end_position]
    assert perf.window.sessions == end_position + 1
    assert_returns(perf.returns, [A, B], range(1, end_position + 1))
    assert perf.warnings == ()


# --- align and performance_window: late listing -----------------------------------------------


def test_late_listing_shortens_both_windows_to_the_common_start():
    # A: S[0..80]. B first trades on S[15], so its first return is S[16].
    # Risk window: returns on S[16]..S[80] = 80 - 16 + 1 = 65 observations.
    # Performance window: first common price is S[15] -> S[15]..S[80] = 66 sessions.
    series = [make_series(A, 0, 80), make_series(B, 15, 80)]

    result = align(series, S[0], S[80])

    assert_returns(result.returns, [A, B], range(16, 81))
    assert result.risk_window.start == S[16]  # 2024-01-25
    assert result.risk_window.observations == 65
    assert codes(result) == ["WINDOW_SHORTENED"]
    text = message(result, "WINDOW_SHORTENED")
    # The message names the ticker, the new window start and the first date with a price. It
    # describes available history; it does not claim an actual listing date.
    assert B in text and day(16) in text and day(15) in text
    # A late listing is a shortened window, not dropped observations.
    assert coverage(result) == {A: (65, 0), B: (65, 0)}

    perf = performance_window(series, S[0], S[80])
    assert perf.window.start == S[15]  # 2024-01-24
    assert perf.window.end == S[80]
    assert perf.window.sessions == 66
    assert_returns(perf.returns, [A, B], range(16, 81))
    # The performance result explains its own shortened start. It does not rely on align(), and
    # nothing is missing inside the window, so there is no gap disclosure.
    assert codes(perf) == ["WINDOW_SHORTENED"]
    text = message(perf, "WINDOW_SHORTENED")
    assert B in text and day(15) in text


@pytest.mark.parametrize(
    "first_bar, expected_positions, expected_codes",
    [
        # B's first price is on the window start: its first return is S[1], nothing is shortened.
        pytest.param(0, range(1, 71), [], id="first-bar-on-window-start"),
        # One session later: first return S[2], one return shorter than possible.
        pytest.param(1, range(2, 71), ["WINDOW_SHORTENED"], id="first-bar-one-session-late"),
    ],
)
def test_shortening_starts_exactly_one_session_after_the_window_start(
    first_bar, expected_positions, expected_codes
):
    series = [make_series(A, 0, 70), make_series(B, first_bar, 70)]
    result = align(series, S[0], S[70])
    assert_returns(result.returns, [A, B], expected_positions)
    assert codes(result) == expected_codes
    if expected_codes:
        assert day(2) in message(result, "WINDOW_SHORTENED")


def test_exactly_60_common_return_observations_is_enough():
    # B's first bar S[10] -> returns on S[11]..S[70] = 60 observations.
    series = [make_series(A, 0, 70), make_series(B, 10, 70)]
    result = align(series, S[0], S[70])
    assert result.risk_window.observations == 60
    assert_returns(result.returns, [A, B], range(11, 71))


def test_59_common_return_observations_is_insufficient_history():
    # B's first bar S[11] -> returns on S[12]..S[70] = 59 observations.
    series = [make_series(A, 0, 70), make_series(B, 11, 70)]
    with pytest.raises(InsufficientHistory) as raised:
        align(series, S[0], S[70])
    assert raised.value.code == "INSUFFICIENT_HISTORY"


def test_performance_is_available_with_60_sessions_while_risk_has_insufficient_history():
    # The two minimums are independent. B's first bar S[11], end S[70]:
    #   risk: returns S[12]..S[70] = 59 < 60 -> InsufficientHistory;
    #   performance: prices S[11]..S[70] = 70 - 11 + 1 = 60 sessions (59 returns) -> available.
    series = [make_series(A, 0, 70), make_series(B, 11, 70)]
    with pytest.raises(InsufficientHistory):
        align(series, S[0], S[70])

    perf = performance_window(series, S[0], S[70])
    assert perf.window.start == S[11]
    assert perf.window.end == S[70]
    assert perf.window.sessions == 60
    assert_returns(perf.returns, [A, B], range(12, 71))  # 59 returns
    assert codes(perf) == ["WINDOW_SHORTENED"]


def test_history_that_begins_after_the_window_end_gives_zero_common_returns():
    # B's first bar is S[100], after the window S[0]..S[70]. Zero candidate returns remain: that is
    # InsufficientHistory (not a division by zero), and performance is unavailable.
    series = [make_series(A, 0, 120), make_series(B, 100, 120)]
    with pytest.raises(InsufficientHistory) as raised:
        align(series, S[0], S[70])
    assert raised.value.code == "INSUFFICIENT_HISTORY"

    perf = performance_window(series, S[0], S[70])
    assert perf.window is None
    assert perf.returns is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]


def test_late_listing_with_a_short_common_history():
    # B first trades on S[30]; to S[70] that is 40 returns (S[31]..S[70]) -> INSUFFICIENT_HISTORY.
    # The performance window S[30]..S[70] has 41 sessions, fewer than 60 -> unavailable.
    series = [make_series(A, 0, 70), make_series(B, 30, 70)]
    with pytest.raises(InsufficientHistory):
        align(series, S[0], S[70])

    perf = performance_window(series, S[0], S[70])
    assert perf.window is None
    assert perf.returns is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]


def test_a_ticker_with_no_bars_inside_the_window_gives_no_common_history():
    # B only has bars on S[0]..S[10]; the window is S[50]..S[120].
    series = [make_series(A, 0, 120), make_series(B, 0, 10)]
    with pytest.raises(InsufficientHistory):
        align(series, S[50], S[120])
    perf = performance_window(series, S[50], S[120])
    assert perf.window is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]


# --- Internal gaps: risk window kept, performance window continuous ---------------------------


def test_one_missing_session_keeps_the_risk_window_and_cuts_the_performance_window():
    # A and B cover S[0..120]; B has no bar on S[40] (2024-02-29).
    # Risk: candidate returns S[1]..S[120] = 120. B loses S[40] (no price) and S[41] (no previous
    # price) -> 120 - 2 = 118 common observations, risk window S[1]..S[120] unchanged.
    # Performance: every ticker is priced on S[41]..S[120] -> 120 - 41 + 1 = 80 sessions, and the
    # window starts at S[41] (2024-03-01), the first session after the missing one. Its returns
    # are S[42]..S[120] = 79 observations; S[41] is the base, not a return.
    series = [make_series(A, 0, 120), make_series(B, 0, 120, missing=(40,))]

    result = align(series, S[0], S[120])

    assert_returns(result.returns, [A, B], [k for k in range(1, 121) if k not in (40, 41)])
    assert result.risk_window.start == S[1]
    assert result.risk_window.end == S[120]
    assert result.risk_window.observations == 118
    assert coverage(result) == {A: (120, 0), B: (118, 2)}
    # 2 / 120 = 1.7%, not above 2%, so only the coverage warning, and it lists only B.
    assert codes(result) == ["DROPPED_OBSERVATIONS"]
    text = message(result, "DROPPED_OBSERVATIONS")
    assert B in text and A not in text

    perf = performance_window(series, S[0], S[120])
    assert perf.window.start == S[41]  # 2024-03-01
    assert perf.window.end == S[120]  # 2024-06-25
    assert perf.window.sessions == 80
    assert_returns(perf.returns, [A, B], range(42, 121))
    assert codes(perf) == ["PERFORMANCE_SUBWINDOW"]
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert B in text and day(40) in text and day(41) in text
    # The two-day return across the gap must not appear in either window.
    assert pd.Timestamp(S[40]) not in result.returns.index
    assert pd.Timestamp(S[41]) not in result.returns.index
    assert pd.Timestamp(S[41]) not in perf.returns.index


def test_a_gap_close_to_the_end_leaves_a_too_short_subwindow_but_risk_is_still_reported():
    # B has no bar on S[80] (2024-04-26); window S[0]..S[120].
    # Performance: the latest run is S[81]..S[120] = 40 sessions < 60 -> unavailable. The earlier
    # run S[0]..S[79] (80 sessions) does not end at the window end, so it must not be used.
    # Risk: 120 candidates minus S[80] and S[81] = 118 observations, still reported.
    series = [make_series(A, 0, 120), make_series(B, 0, 120, missing=(80,))]

    result = align(series, S[0], S[120])
    assert result.risk_window.observations == 118
    assert coverage(result) == {A: (120, 0), B: (118, 2)}

    perf = performance_window(series, S[0], S[120])
    assert perf.window is None
    assert perf.returns is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]
    text = message(perf, "PERFORMANCE_UNAVAILABLE")
    assert B in text and day(80) in text


@pytest.mark.parametrize(
    "missing_position, available",
    [
        # Run S[61]..S[120] = 120 - 61 + 1 = 60 sessions (59 returns): long enough.
        pytest.param(60, True, id="run-of-60-sessions"),
        # Run S[62]..S[120] = 59 sessions: one short.
        pytest.param(61, False, id="run-of-59-sessions"),
    ],
)
def test_performance_window_needs_at_least_60_sessions(missing_position, available):
    series = [make_series(A, 0, 120), make_series(B, 0, 120, missing=(missing_position,))]
    perf = performance_window(series, S[0], S[120])
    if available:
        assert perf.window.start == S[61]  # 2024-04-01
        assert perf.window.end == S[120]
        assert perf.window.sessions == 60
        assert_returns(perf.returns, [A, B], range(62, 121))  # 59 returns
        assert codes(perf) == ["PERFORMANCE_SUBWINDOW"]
    else:
        assert perf.window is None
        assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]


def test_the_latest_gap_decides_the_subwindow_and_earlier_gaps_still_cost_risk_observations():
    # Window S[0]..S[130]. B misses S[30]; A misses S[70] (2024-04-12).
    # Risk: 130 candidates minus S[30], S[31], S[70], S[71] = 126 common observations. Each
    # ticker has 130 - 2 = 128 valid returns of its own; 2 / 130 = 1.5% each (not above 2%).
    # Performance: latest run is S[71]..S[130] = 60 sessions (2024-04-15 .. 2024-07-10). The older
    # gap on S[30] plays no part and must not be named.
    series = [make_series(A, 0, 130, missing=(70,)), make_series(B, 0, 130, missing=(30,))]

    result = align(series, S[0], S[130])
    assert_returns(result.returns, [A, B], [k for k in range(1, 131) if k not in (30, 31, 70, 71)])
    assert result.risk_window.observations == 126
    assert coverage(result) == {A: (128, 2), B: (128, 2)}
    assert codes(result) == ["DROPPED_OBSERVATIONS"]
    text = message(result, "DROPPED_OBSERVATIONS")
    assert A in text and B in text

    perf = performance_window(series, S[0], S[130])
    assert perf.window.start == S[71]
    assert perf.window.end == S[130]
    assert perf.window.sessions == 60
    assert_returns(perf.returns, [A, B], range(72, 131))
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert A in text and day(70) in text
    assert B not in text


def test_two_tickers_missing_the_same_session_are_both_named():
    series = [make_series(A, 0, 120, missing=(40,)), make_series(B, 0, 120, missing=(40,))]

    result = align(series, S[0], S[120])
    assert result.risk_window.observations == 118  # S[40] and S[41] lost once, not twice
    assert coverage(result) == {A: (118, 2), B: (118, 2)}

    perf = performance_window(series, S[0], S[120])
    assert perf.window.start == S[41]
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert A in text and B in text and day(40) in text


def test_a_gap_just_before_the_window_end_shortens_the_risk_window_and_removes_performance():
    # B has no bar on S[119]; window S[0]..S[120].
    # Risk: B loses S[119] (no price) and S[120] (no previous price) -> common returns
    # S[1]..S[118] = 118 observations, so the risk window ends at S[118] (2024-06-21).
    # Performance: the latest run ending at S[120] is S[120] alone = 1 session -> unavailable.
    series = [make_series(A, 0, 120), make_series(B, 0, 120, missing=(119,))]

    result = align(series, S[0], S[120])
    assert_returns(result.returns, [A, B], range(1, 119))
    assert result.risk_window.start == S[1]
    assert result.risk_window.end == S[118]
    assert result.risk_window.observations == 118
    assert coverage(result) == {A: (120, 0), B: (118, 2)}
    assert codes(result) == ["DROPPED_OBSERVATIONS"]

    perf = performance_window(series, S[0], S[120])
    assert perf.window is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]


def test_late_listing_and_an_internal_gap_together():
    # A: S[0..120]. B first trades on S[15]. C misses S[50] (2024-03-14). Window S[0]..S[120].
    # Common start: B's first return, S[16]. Candidates S[16]..S[120] = 105. C loses S[50] and
    # S[51] -> 105 - 2 = 103 observations; 2 / 105 = 1.9%, not above 2%.
    # Performance: latest all-priced run is S[51]..S[120] = 70 sessions, which starts after the
    # shortened start S[15], so the gap is disclosed (and names C, not B).
    series = [
        make_series(A, 0, 120),
        make_series(B, 15, 120),
        make_series(C, 0, 120, missing=(50,)),
    ]

    result = align(series, S[0], S[120])
    assert_returns(result.returns, [A, B, C], [k for k in range(16, 121) if k not in (50, 51)])
    assert result.risk_window.start == S[16]
    assert result.risk_window.observations == 103
    assert coverage(result) == {A: (105, 0), B: (105, 0), C: (103, 2)}
    assert codes(result) == ["DROPPED_OBSERVATIONS", "WINDOW_SHORTENED"]
    assert B in message(result, "WINDOW_SHORTENED")

    perf = performance_window(series, S[0], S[120])
    assert perf.window.start == S[51]  # 2024-03-15
    assert perf.window.end == S[120]
    assert perf.window.sessions == 70
    # The performance result reports both its shortened start (B) and its gap subwindow (C).
    assert codes(perf) == ["PERFORMANCE_SUBWINDOW", "WINDOW_SHORTENED"]
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert C in text and day(50) in text
    assert B not in text
    text = message(perf, "WINDOW_SHORTENED")
    assert B in text and day(15) in text
    assert C not in text


# --- Coverage counts: each missing return date is counted once ---------------------------------


def test_adjacent_missing_bars_overlap_and_are_counted_once():
    # B has no bars on S[40] and S[41]; window S[0]..S[150], so 150 candidate returns.
    # B has no valid return on S[40] (no price), S[41] (no price) and S[42] (no previous price):
    # 3 missing return dates, not 2 x 2 = 4. Valid = 150 - 3 = 147, and the common count is 147.
    # 3 / 150 = 2.00%, not strictly above 2%, so no DATA_QUALITY. (Counting 4 would give 2.67%.)
    series = [make_series(A, 0, 150), make_series(B, 0, 150, missing=(40, 41))]

    result = align(series, S[0], S[150])

    assert_returns(result.returns, [A, B], [k for k in range(1, 151) if k not in (40, 41, 42)])
    assert result.risk_window.observations == 147
    assert coverage(result) == {A: (150, 0), B: (147, 3)}
    assert codes(result) == ["DROPPED_OBSERVATIONS"]

    # Performance: every ticker is priced from S[42] on -> S[42]..S[150] = 109 sessions.
    perf = performance_window(series, S[0], S[150])
    assert perf.window.start == S[42]
    assert perf.window.sessions == 109
    assert_returns(perf.returns, [A, B], range(43, 151))
    text = message(perf, "PERFORMANCE_SUBWINDOW")
    assert B in text and day(41) in text  # the latest missing session


# --- A missing bar at the requested end ----------------------------------------------------------


def test_a_missing_bar_at_the_requested_end_is_not_hidden_by_moving_the_end():
    # B has no bar on the requested end S[120] (2024-06-25); A does. The end is not moved.
    # Risk: B loses only the return dated S[120] (there is no S[121] in the window), so the missing
    # endpoint counts once: B valid = 120 - 1 = 119, common observations S[1]..S[119] = 119, and
    # the risk window ends at S[119] (2024-06-24). 1 / 120 = 0.8%, so no DATA_QUALITY.
    # Performance: no run of priced sessions ends at S[120] -> unavailable. The earlier run
    # S[0]..S[119] (120 sessions) does not end at the requested endpoint, so it is not used.
    series = [make_series(A, 0, 120), make_series(B, 0, 119)]

    result = align(series, S[0], S[120])
    assert_returns(result.returns, [A, B], range(1, 120))
    assert result.risk_window.start == S[1]
    assert result.risk_window.end == S[119]
    assert result.risk_window.observations == 119
    assert coverage(result) == {A: (120, 0), B: (119, 1)}
    assert codes(result) == ["DROPPED_OBSERVATIONS"]

    perf = performance_window(series, S[0], S[120])
    assert perf.window is None
    assert perf.returns is None
    assert codes(perf) == ["PERFORMANCE_UNAVAILABLE"]
    text = message(perf, "PERFORMANCE_UNAVAILABLE")
    assert B in text and day(120) in text

    # The caller can choose an earlier endpoint explicitly (for example from valuation_session())
    # and rerun: both functions then see a complete window S[0]..S[119].
    rerun = align(series, S[0], S[119])
    assert_returns(rerun.returns, [A, B], range(1, 120))
    assert coverage(rerun) == {A: (119, 0), B: (119, 0)}
    assert rerun.warnings == ()
    rerun_perf = performance_window(series, S[0], S[119])
    assert (rerun_perf.window.start, rerun_perf.window.end) == (S[0], S[119])
    assert rerun_perf.window.sessions == 120
    assert rerun_perf.warnings == ()


@pytest.mark.parametrize(
    "end, sufficient",
    [
        # B misses S[60]: common returns S[1]..S[59] = 59 < 60.
        pytest.param(60, False, id="59-observations-left"),
        # B misses S[61]: common returns S[1]..S[60] = 60, enough.
        pytest.param(61, True, id="60-observations-left"),
    ],
)
def test_the_60_observation_minimum_applies_after_a_missing_end_bar(end, sufficient):
    series = [make_series(A, 0, end), make_series(B, 0, end - 1)]
    if not sufficient:
        with pytest.raises(InsufficientHistory) as raised:
            align(series, S[0], S[end])
        assert raised.value.code == "INSUFFICIENT_HISTORY"
        return
    result = align(series, S[0], S[end])
    assert result.risk_window.end == S[end - 1]
    assert result.risk_window.observations == 60
    assert coverage(result) == {A: (61, 0), B: (60, 1)}


# --- Data-quality warning: more than 2% dropped -----------------------------------------------


@pytest.mark.parametrize(
    "end, expect_data_quality",
    [
        # Candidates S[1]..S[200] = 200. B misses S[20] and S[40], losing S[20], S[21], S[40],
        # S[41] = 4 returns. 4 / 200 = 2.00%: not more than 2%.
        pytest.param(200, False, id="exactly-2-percent"),
        # Candidates S[1]..S[199] = 199. 4 / 199 = 2.01%: more than 2%.
        pytest.param(199, True, id="just-over-2-percent"),
    ],
)
def test_data_quality_warning_when_more_than_2_percent_of_a_tickers_returns_are_dropped(
    end, expect_data_quality
):
    series = [make_series(A, 0, end), make_series(B, 0, end, missing=(20, 40))]

    result = align(series, S[0], S[end])

    assert result.risk_window.observations == end - 4
    assert coverage(result) == {A: (end, 0), B: (end - 4, 4)}
    if expect_data_quality:
        assert codes(result) == ["DATA_QUALITY", "DROPPED_OBSERVATIONS"]
        text = message(result, "DATA_QUALITY")
        assert B in text and A not in text
    else:
        assert codes(result) == ["DROPPED_OBSERVATIONS"]


# --- Inputs, shape and isolation ----------------------------------------------------------------


@pytest.mark.parametrize("function", [align, performance_window])
def test_invalid_inputs_are_rejected(function):
    series = [make_series(A, 0, 70), make_series(B, 0, 70)]
    with pytest.raises(ValueError):
        function([], S[0], S[70])  # nothing to align
    with pytest.raises(ValueError):
        function([make_series(A, 0, 70), make_series(A, 0, 70)], S[0], S[70])  # duplicate ticker
    with pytest.raises(ValueError):
        function(series, S[70], S[0])  # start after end
    with pytest.raises(ValueError):
        # Sat 2024-04-13 .. Sun 2024-04-14 contains no XNYS session to normalize to.
        function(series, date(2024, 4, 13), date(2024, 4, 14))


@pytest.mark.parametrize(
    "specs",
    [
        pytest.param({A: (0, 120, ()), B: (0, 120, ())}, id="complete"),
        pytest.param({A: (0, 120, ()), B: (15, 120, ())}, id="late-listing"),
        pytest.param({A: (0, 120, ()), B: (0, 120, (40,))}, id="gap"),
        pytest.param({A: (0, 120, ()), B: (15, 120, ()), C: (0, 120, (50,))}, id="late-and-gap"),
    ],
)
def test_performance_returns_are_the_risk_returns_inside_the_continuous_window(specs):
    series = [make_series(t, first, last, missing) for t, (first, last, missing) in specs.items()]

    risk = align(series, S[0], S[120])
    perf = performance_window(series, S[0], S[120])

    assert risk.risk_window.observations == len(risk.returns)
    assert risk.risk_window.start == risk.returns.index[0].date()
    assert perf.window.end == S[120]
    assert perf.window.sessions == len(perf.returns) + 1
    # Every return in the continuous window is also a common risk observation, with equal values.
    shared = perf.returns.index
    assert shared.isin(risk.returns.index).all()
    # Identity tolerance from PLAN section 6, rule 8. Index, columns and counts stay exact.
    identity = pytest.approx(risk.returns.loc[shared].to_numpy(), rel=1e-9, abs=1e-12)
    assert perf.returns.to_numpy() == identity
    if not any(missing for _, _, missing in specs.values()):
        # Nothing is missing, so the two windows hold exactly the same dates and columns.
        assert perf.returns.index.equals(risk.returns.index)
        assert list(perf.returns.columns) == list(risk.returns.columns)
        assert perf.returns.to_numpy() == identity


def test_changing_a_result_does_not_affect_later_calls():
    series = [make_series(A, 0, 70), make_series(B, 0, 70)]
    first = align(series, S[0], S[70])
    first.returns.iloc[0, 0] = 999.0
    second = align(series, S[0], S[70])
    assert_returns(second.returns, [A, B], range(1, 71))

    perf = performance_window(series, S[0], S[70])
    perf.returns.iloc[0, 0] = 999.0
    assert_returns(performance_window(series, S[0], S[70]).returns, [A, B], range(1, 71))


# --- valuation_session -------------------------------------------------------------------------
# Real dates here. 2024-07-04 is a holiday, so the sessions around it are, newest first:
# 07-10, 07-09, 07-08, 07-05, 07-03, 07-02, 07-01, 06-28.

AFTER_CLOSE = datetime(2024, 7, 10, 21, 0, tzinfo=UTC)  # 17:00 EDT, the 07-10 close has passed
BEFORE_CLOSE = datetime(2024, 7, 10, 15, 0, tzinfo=UTC)  # 11:00 EDT, the 07-10 close is ahead


def bars(ticker: str, dates: list[str]) -> PriceSeries:
    n = len(dates)
    frame = pd.DataFrame(
        {
            "close": [200.0 + 7.0 * i for i in range(n)],
            "adj_close": [100.0 + 3.0 * i for i in range(n)],
        },
        index=pd.DatetimeIndex(dates),
    )
    return PriceSeries(ticker, "synthetic-test", frame)


def test_valuation_session_is_the_latest_completed_session_when_everyone_has_a_bar():
    series = [bars(A, ["2024-07-09", "2024-07-10"]), bars(B, ["2024-07-09", "2024-07-10"])]
    result = valuation_session(series, AFTER_CLOSE)
    assert result.session == date(2024, 7, 10)
    assert result.sessions_back == 0
    assert result.warnings == ()


def test_a_bar_for_a_session_that_has_not_closed_is_never_chosen():
    # The 07-10 bars are provisional at 11:00 EDT. The latest completed session is 07-09.
    series = [bars(A, ["2024-07-09", "2024-07-10"]), bars(B, ["2024-07-09", "2024-07-10"])]
    result = valuation_session(series, BEFORE_CLOSE)
    assert result.session == date(2024, 7, 9)
    assert result.sessions_back == 0
    assert result.warnings == ()


def test_a_lagging_ticker_moves_the_valuation_session_back_with_a_warning():
    # A has 07-10, B stops at 07-09: the latest session both have is 07-09, one session back.
    series = [
        bars(A, ["2024-07-08", "2024-07-09", "2024-07-10"]),
        bars(B, ["2024-07-08", "2024-07-09"]),
    ]
    result = valuation_session(series, AFTER_CLOSE)
    assert result.session == date(2024, 7, 9)
    assert result.sessions_back == 1
    assert codes(result) == ["VALUATION_SESSION_FALLBACK"]
    text = message(result, "VALUATION_SESSION_FALLBACK")
    assert B in text and "2024-07-10" in text and "2024-07-09" in text


def test_fallback_warning_is_one_warning_naming_every_lagging_ticker():
    # Latest completed session 07-10. A stops at 07-09, B at 07-08, C has 07-10.
    # Latest common session = 07-08, two sessions back. A and B lack 07-10; C does not.
    series = [
        bars(A, ["2024-07-05", "2024-07-08", "2024-07-09"]),
        bars(B, ["2024-07-05", "2024-07-08"]),
        bars(C, ["2024-07-05", "2024-07-08", "2024-07-09", "2024-07-10"]),
    ]
    result = valuation_session(series, AFTER_CLOSE)
    assert result.session == date(2024, 7, 8)
    assert result.sessions_back == 2
    assert codes(result) == ["VALUATION_SESSION_FALLBACK"]
    text = message(result, "VALUATION_SESSION_FALLBACK")
    assert A in text and B in text and C not in text
    assert "2024-07-10" in text and "2024-07-08" in text


def test_the_valuation_session_is_the_latest_session_every_ticker_has_not_each_tickers_latest():
    # A: 07-05, 07-08, 07-09 (no 07-10). B: 07-05, 07-08, 07-10 (no 07-09).
    # Common sessions: 07-05 and 07-08. Latest = 07-08, two sessions before 07-10.
    series = [
        bars(A, ["2024-07-05", "2024-07-08", "2024-07-09"]),
        bars(B, ["2024-07-05", "2024-07-08", "2024-07-10"]),
    ]
    result = valuation_session(series, AFTER_CLOSE)
    assert result.session == date(2024, 7, 8)
    assert result.sessions_back == 2
    assert codes(result) == ["VALUATION_SESSION_FALLBACK"]


def test_sessions_back_counts_sessions_not_calendar_days_so_a_holiday_is_not_a_session():
    # Latest completed session is Mon 07-08. B stops at Wed 07-03: Mon 07-08 (0), Fri 07-05 (1),
    # Wed 07-03 (2). Thu 07-04 is a holiday and is not counted.
    now = datetime(2024, 7, 8, 21, 0, tzinfo=UTC)
    series = [
        bars(A, ["2024-07-02", "2024-07-03", "2024-07-05", "2024-07-08"]),
        bars(B, ["2024-07-02", "2024-07-03"]),
    ]
    result = valuation_session(series, now)
    assert result.session == date(2024, 7, 3)
    assert result.sessions_back == 2


A_FULL = [
    "2024-06-28",
    "2024-07-01",
    "2024-07-02",
    "2024-07-03",
    "2024-07-05",
    "2024-07-08",
    "2024-07-09",
    "2024-07-10",
]


def test_a_valuation_session_five_sessions_back_is_still_accepted():
    # From 07-10: 07-09 (1), 07-08 (2), 07-05 (3), 07-03 (4), 07-02 (5).
    series = [bars(A, A_FULL), bars(B, ["2024-06-28", "2024-07-01", "2024-07-02"])]
    result = valuation_session(series, AFTER_CLOSE)
    assert result.session == date(2024, 7, 2)
    assert result.sessions_back == 5
    assert codes(result) == ["VALUATION_SESSION_FALLBACK"]


def test_a_valuation_session_six_sessions_back_is_data_unavailable():
    # B's latest bar is 07-01, six sessions before 07-10 (07-02 is the fifth).
    series = [bars(A, A_FULL), bars(B, ["2024-06-28", "2024-07-01"])]
    with pytest.raises(DataUnavailable) as raised:
        valuation_session(series, AFTER_CLOSE)
    assert raised.value.code == "DATA_UNAVAILABLE"


def test_no_common_session_at_all_is_data_unavailable():
    series = [bars(A, ["2024-07-09", "2024-07-10"]), bars(B, ["2024-07-05"])]
    with pytest.raises(DataUnavailable):
        valuation_session(series, AFTER_CLOSE)


def test_valuation_session_rejects_bad_inputs():
    series = [bars(A, ["2024-07-09", "2024-07-10"])]
    with pytest.raises(ValueError):
        valuation_session([], AFTER_CLOSE)
    with pytest.raises(ValueError):
        valuation_session(series, datetime(2024, 7, 10, 21, 0))  # naive `now`
