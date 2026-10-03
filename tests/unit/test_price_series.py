from datetime import date

import numpy as np
import pandas as pd
import pytest

from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import MarketDataProvider, PriceSeries

# 2025-11-26 (Wed), 2025-11-28 (Fri, after the Thanksgiving holiday), 2025-12-01 (Mon)
SESSIONS = ["2025-11-25", "2025-11-26", "2025-11-28", "2025-12-01"]


def make_frame(dates=SESSIONS, close=None, adj_close=None) -> pd.DataFrame:
    n = len(dates)
    return pd.DataFrame(
        {
            "close": close if close is not None else [100.0 + i for i in range(n)],
            "adj_close": adj_close if adj_close is not None else [99.0 + i for i in range(n)],
        },
        index=pd.DatetimeIndex(dates),
    )


def make_series(**kwargs) -> PriceSeries:
    return PriceSeries("TEST.DEMO", "synthetic-test", make_frame(**kwargs))


def test_valid_series_exposes_data_and_dates():
    series = make_series()
    assert series.ticker == "TEST.DEMO"
    assert series.source == "synthetic-test"
    assert series.first_date == date(2025, 11, 25)
    assert series.last_date == date(2025, 12, 1)
    assert len(series) == 4
    frame = series.to_frame()
    assert list(frame.columns) == ["close", "adj_close"]
    assert frame.loc["2025-11-28", "close"] == pytest.approx(102.0, abs=1e-6)
    assert frame.loc["2025-11-28", "adj_close"] == pytest.approx(101.0, abs=1e-6)


def test_integer_prices_become_float64_and_columns_are_ordered():
    frame = make_frame(close=[10, 11, 12, 13], adj_close=[9, 10, 11, 12])[["adj_close", "close"]]
    result = PriceSeries("TEST.DEMO", "synthetic-test", frame).to_frame()
    assert list(result.columns) == ["close", "adj_close"]
    assert (result.dtypes == "float64").all()


def test_holiday_and_weekend_are_not_gaps():
    # No bar on Thanksgiving or the weekend is correct: the series has every session.
    series = make_series()
    expected = consecutive_sessions(series.first_date, series.last_date)
    assert tuple(ts.date() for ts in series.to_frame().index) == expected


def test_missing_session_is_preserved_as_a_gap():
    dates = ["2025-11-25", "2025-11-28", "2025-12-01"]  # 2025-11-26 is a session with no bar
    series = make_series(dates=dates, close=[100.0, 102.0, 103.0], adj_close=[99.0, 101.0, 102.0])
    frame = series.to_frame()
    assert len(frame) == 3
    assert pd.Timestamp("2025-11-26") not in frame.index
    assert not frame.isna().any().any()
    expected = consecutive_sessions(series.first_date, series.last_date)
    present = {ts.date() for ts in frame.index}
    assert [d for d in expected if d not in present] == [date(2025, 11, 26)]
    assert frame["close"].tolist() == pytest.approx([100.0, 102.0, 103.0], abs=1e-6)


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
def test_non_finite_prices_are_rejected_not_filled(value):
    with pytest.raises(ValueError, match="finite"):
        make_series(close=[100.0, value, 102.0, 103.0])
    with pytest.raises(ValueError, match="finite"):
        make_series(adj_close=[99.0, 100.0, value, 102.0])


@pytest.mark.parametrize("value", [0.0, -1.0])
def test_non_positive_prices_are_rejected(value):
    with pytest.raises(ValueError, match="positive"):
        make_series(close=[100.0, value, 102.0, 103.0])


def test_unsorted_index_is_rejected():
    with pytest.raises(ValueError, match="sorted"):
        make_series(dates=["2025-11-26", "2025-11-25", "2025-11-28", "2025-12-01"])


def test_duplicate_dates_are_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        make_series(dates=["2025-11-25", "2025-11-25", "2025-11-28", "2025-12-01"])


def test_bar_on_a_holiday_is_rejected():
    with pytest.raises(ValueError, match="non-session"):
        make_series(dates=["2025-11-26", "2025-11-27", "2025-11-28", "2025-12-01"])


def test_bar_on_a_weekend_is_rejected():
    with pytest.raises(ValueError, match="non-session"):
        make_series(dates=["2025-11-28", "2025-11-29", "2025-12-01", "2025-12-02"])


def test_timestamps_with_a_time_of_day_are_rejected():
    with pytest.raises(ValueError, match="time of day"):
        make_series(dates=["2025-11-25 16:00", "2025-11-26", "2025-11-28", "2025-12-01"])


def test_timezone_aware_index_is_rejected():
    frame = make_frame()
    frame.index = frame.index.tz_localize("UTC")
    with pytest.raises(ValueError, match="timezone-naive"):
        PriceSeries("TEST.DEMO", "synthetic-test", frame)


def test_non_datetime_index_is_rejected():
    frame = make_frame()
    frame.index = pd.RangeIndex(len(frame))
    with pytest.raises(ValueError, match="DatetimeIndex"):
        PriceSeries("TEST.DEMO", "synthetic-test", frame)


def test_wrong_columns_are_rejected():
    with pytest.raises(ValueError, match="columns"):
        PriceSeries("TEST.DEMO", "synthetic-test", make_frame().drop(columns=["adj_close"]))
    with pytest.raises(ValueError, match="columns"):
        PriceSeries("TEST.DEMO", "synthetic-test", make_frame().assign(volume=1.0))


def test_non_numeric_prices_are_rejected():
    frame = make_frame().astype({"close": "object"})
    frame["close"] = ["100", "101", "102", "103"]
    with pytest.raises(ValueError, match="numeric"):
        PriceSeries("TEST.DEMO", "synthetic-test", frame)


def test_empty_data_is_rejected():
    with pytest.raises(ValueError, match="at least one bar"):
        PriceSeries("TEST.DEMO", "synthetic-test", make_frame().iloc[0:0])


def test_non_dataframe_is_rejected():
    with pytest.raises(TypeError):
        PriceSeries("TEST.DEMO", "synthetic-test", [100.0, 101.0])  # type: ignore[arg-type]


@pytest.mark.parametrize("ticker, source", [("", "src"), ("  ", "src"), ("T", ""), ("T", " ")])
def test_blank_ticker_or_source_is_rejected(ticker, source):
    with pytest.raises(ValueError):
        PriceSeries(ticker, source, make_frame())


def test_mutating_the_input_frame_does_not_change_the_series():
    frame = make_frame()
    series = PriceSeries("TEST.DEMO", "synthetic-test", frame)
    frame.loc["2025-11-25", "close"] = 1.0
    frame.loc[pd.Timestamp("2025-12-02")] = [5.0, 5.0]
    frame["extra"] = 1.0
    result = series.to_frame()
    assert result.loc["2025-11-25", "close"] == pytest.approx(100.0, abs=1e-6)
    assert len(result) == 4
    assert list(result.columns) == ["close", "adj_close"]


def test_mutating_a_returned_frame_does_not_change_the_series():
    series = make_series()
    returned = series.to_frame()
    returned.loc["2025-11-25", "close"] = 1.0
    returned.loc[pd.Timestamp("2025-12-02")] = [5.0, 5.0]
    returned.drop(index=pd.Timestamp("2025-12-01"), inplace=True)
    again = series.to_frame()
    assert again.loc["2025-11-25", "close"] == pytest.approx(100.0, abs=1e-6)
    assert len(again) == 4
    assert len(series) == 4


def test_each_read_returns_an_independent_frame():
    series = make_series()
    first, second = series.to_frame(), series.to_frame()
    assert first is not second
    first.iloc[0, 0] = 1.0
    assert second.iloc[0, 0] == pytest.approx(100.0, abs=1e-6)


def shares_buffers(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    """True when the two frames share memory for any column or for the index."""
    arrays_a = [a.index.to_numpy(), *(a[c].to_numpy() for c in a.columns)]
    arrays_b = [b.index.to_numpy(), *(b[c].to_numpy() for c in b.columns)]
    return any(np.shares_memory(x, y) for x in arrays_a for y in arrays_b)


def test_construction_shares_no_memory_with_the_input_frame():
    frame = make_frame()
    series = PriceSeries("TEST.DEMO", "synthetic-test", frame)
    assert not shares_buffers(frame, series._frame)


def test_each_read_shares_no_memory_with_the_stored_frame_or_other_reads():
    series = make_series()
    first, second = series.to_frame(), series.to_frame()
    assert not shares_buffers(first, series._frame)
    assert not shares_buffers(first, second)


def test_index_buffer_mutation_does_not_change_the_series():
    frame = make_frame()
    series = PriceSeries("TEST.DEMO", "synthetic-test", frame)
    returned = series.to_frame()
    # Reach the index's raw buffer the way a caller bypassing the public API could.
    for index in (frame.index, returned.index):
        buffer = index._data._ndarray
        buffer.flags.writeable = True
        buffer[0] = np.datetime64("2025-11-27", "ns")
    again = series.to_frame()
    assert again.index[0] == pd.Timestamp("2025-11-25")
    assert series.first_date == date(2025, 11, 25)


@pytest.mark.parametrize("column", ["close", "adj_close"])
@pytest.mark.parametrize("imaginary", [0.0, 1.0])
def test_complex_prices_are_rejected_before_conversion(column, imaginary):
    frame = make_frame()
    frame[column] = frame[column].astype("complex128") + 1j * imaginary
    with pytest.raises(ValueError, match="complex"):
        PriceSeries("TEST.DEMO", "synthetic-test", frame)


def test_bar_before_the_supported_calendar_range_is_rejected():
    frame = make_frame(dates=["1999-12-30", "1999-12-31", "2000-01-03", "2000-01-04"])
    with pytest.raises(ValueError, match="outside the supported calendar range"):
        PriceSeries("TEST.DEMO", "synthetic-test", frame)


def test_series_is_frozen():
    series = make_series()
    with pytest.raises(AttributeError):
        series.ticker = "OTHER"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        series._frame = make_frame()  # type: ignore[misc]


def test_equality_compares_ticker_source_and_data():
    assert make_series() == make_series()
    assert make_series() != PriceSeries("OTHER", "synthetic-test", make_frame())
    assert make_series() != PriceSeries("TEST.DEMO", "other-source", make_frame())
    assert make_series() != make_series(close=[100.0, 101.0, 102.0, 104.0])


def test_provider_protocol_is_structural():
    class FakeProvider:
        def get_series(self, ticker: str, start: date, end: date) -> PriceSeries:
            return PriceSeries(ticker, "fake", make_frame())

    class NotAProvider:
        pass

    provider = FakeProvider()
    assert isinstance(provider, MarketDataProvider)
    assert not isinstance(NotAProvider(), MarketDataProvider)
    assert provider.get_series("TEST.DEMO", date(2025, 11, 25), date(2025, 12, 1)).source == "fake"
