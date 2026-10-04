"""Tests for YFinanceProvider using fake yfinance tickers and fully synthetic frames.

No test here touches the network. The frames reproduce the shape of a yfinance daily response
(exchange-local midnight index, `Close` and `Adj Close` columns) with invented numbers.
The one live test runs only with `pytest -m live`.
"""

from datetime import date

import numpy as np
import pandas as pd
import pytest
from yfinance import exceptions as yf_exceptions

from copilot.market_data.provider import (
    MarketDataError,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)
from copilot.market_data.yfinance_provider import YFINANCE_SOURCE, YFinanceProvider

SESSIONS = ["2024-03-04", "2024-03-05", "2024-03-06", "2024-03-07", "2024-03-08"]


def yahoo_frame(
    sessions=SESSIONS, close=(10.0, 11.0, 12.0, 13.0, 14.0), adj=(9.0, 9.9, 10.8, 11.7, 12.6)
):
    index = pd.DatetimeIndex(sessions).tz_localize("America/New_York")
    return pd.DataFrame(
        {
            "Open": 1.0,
            "High": 1.0,
            "Low": 1.0,
            "Close": list(close),
            "Adj Close": list(adj),
            "Volume": 100,
        },
        index=index,
    )


class FakeTicker:
    def __init__(self, history=None, info=None, error=None):
        self._history = history
        self._info = info
        self._error = error
        self.history_calls = []
        self.info_calls = 0

    def history(self, **kwargs):
        self.history_calls.append(kwargs)
        if self._error:
            raise self._error
        return self._history

    def get_info(self):
        self.info_calls += 1
        if self._error:
            raise self._error
        return self._info


def provider_for(fake):
    created = []

    def factory(symbol):
        created.append(symbol)
        return fake

    provider = YFinanceProvider(ticker_factory=factory)
    provider.created = created
    return provider


def fetch(fake, ticker="ABC", start=date(2024, 3, 4), end=date(2024, 3, 8)):
    return provider_for(fake).get_series(ticker, start, end)


def test_maps_raw_and_adjusted_close_and_labels_the_source():
    series = fetch(FakeTicker(history=yahoo_frame()))
    frame = series.to_frame()

    assert list(frame.columns) == ["close", "adj_close"]
    assert frame["close"].tolist() == pytest.approx([10.0, 11.0, 12.0, 13.0, 14.0])
    assert frame["adj_close"].tolist() == pytest.approx([9.0, 9.9, 10.8, 11.7, 12.6])
    assert series.ticker == "ABC"
    assert series.source == YFINANCE_SOURCE
    assert (series.first_date, series.last_date) == (date(2024, 3, 4), date(2024, 3, 8))


def test_index_is_timezone_naive_session_dates():
    frame = fetch(FakeTicker(history=yahoo_frame())).to_frame()

    assert frame.index.tz is None
    assert frame.index[0] == pd.Timestamp("2024-03-04")


def test_raw_and_adjusted_come_from_one_unadjusted_request():
    fake = FakeTicker(history=yahoo_frame())
    provider = provider_for(fake)
    provider.get_series("ABC", date(2024, 3, 4), date(2024, 3, 8))

    assert provider.created == ["ABC"]
    assert len(fake.history_calls) == 1
    call = fake.history_calls[0]
    assert call["auto_adjust"] is False
    assert call["interval"] == "1d"
    assert call["start"] == "2024-03-04"
    assert call["end"] == "2024-03-09"  # yfinance's end is exclusive, so end + 1 day


def test_bars_outside_the_requested_range_are_dropped():
    wide = yahoo_frame()
    series = fetch(FakeTicker(history=wide), start=date(2024, 3, 5), end=date(2024, 3, 7))

    assert (series.first_date, series.last_date) == (date(2024, 3, 5), date(2024, 3, 7))
    assert len(series) == 3


def test_bar_with_a_missing_price_becomes_a_gap_not_a_filled_value():
    frame = yahoo_frame()
    frame.iloc[2, frame.columns.get_loc("Adj Close")] = np.nan
    series = fetch(FakeTicker(history=frame))
    result = series.to_frame()

    assert len(series) == 4
    assert pd.Timestamp("2024-03-06") not in result.index
    assert result["close"].tolist() == pytest.approx([10.0, 11.0, 13.0, 14.0])
    assert result["adj_close"].tolist() == pytest.approx([9.0, 9.9, 11.7, 12.6])


def test_all_bars_incomplete_is_an_error_not_an_empty_series():
    frame = yahoo_frame()
    frame["Close"] = np.nan

    with pytest.raises(UnknownTicker, match="no complete prices"):
        fetch(FakeTicker(history=frame))


@pytest.mark.parametrize("history", [pd.DataFrame(), None])
def test_empty_or_missing_history_is_an_unknown_ticker(history):
    with pytest.raises(UnknownTicker, match="ZZZZ"):
        fetch(FakeTicker(history=history), ticker="ZZZZ")


def test_missing_price_columns_are_provider_unavailable():
    frame = yahoo_frame().drop(columns=["Adj Close"])

    with pytest.raises(ProviderUnavailable, match="columns"):
        fetch(FakeTicker(history=frame))


def test_non_session_bar_is_provider_unavailable():
    frame = yahoo_frame(sessions=["2024-03-02", "2024-03-04"], close=(1, 2), adj=(1, 2))

    with pytest.raises(ProviderUnavailable, match="unusable prices"):
        fetch(FakeTicker(history=frame), start=date(2024, 3, 1), end=date(2024, 3, 8))


def test_non_positive_price_is_provider_unavailable():
    frame = yahoo_frame(close=(10, 0, 12, 13, 14))

    with pytest.raises(ProviderUnavailable, match="unusable prices"):
        fetch(FakeTicker(history=frame))


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (yf_exceptions.YFRateLimitError(), RateLimited),
        (yf_exceptions.YFTickerMissingError("ABC", "delisted"), UnknownTicker),
        (yf_exceptions.YFPricesMissingError("ABC", "no data"), UnknownTicker),
        (yf_exceptions.YFInvalidPeriodError("ABC", "x", "1d"), ProviderUnavailable),
        (ConnectionError("network down"), ProviderUnavailable),
        (RuntimeError("anything else"), ProviderUnavailable),
    ],
)
def test_yahoo_errors_map_to_typed_errors(raised, expected):
    with pytest.raises(expected) as caught:
        fetch(FakeTicker(error=raised))

    assert type(caught.value) is expected
    assert isinstance(caught.value, MarketDataError)
    assert caught.value.__cause__ is raised


def test_get_series_rejects_bad_arguments_before_fetching():
    fake = FakeTicker(history=yahoo_frame())
    provider = provider_for(fake)

    with pytest.raises(ValueError, match="after end"):
        provider.get_series("ABC", date(2024, 3, 8), date(2024, 3, 4))
    for bad in ("", "  ", None, 5):
        with pytest.raises(ValueError, match="ticker"):
            provider.get_series(bad, date(2024, 3, 4), date(2024, 3, 8))
    assert fake.history_calls == []


def test_info_is_normalized_into_security_info():
    info = {
        "longName": " Acme Corp ",
        "quoteType": "equity",
        "currency": "usd",
        "exchange": "NMS",
        "fullExchangeName": "NasdaqGS",
        "country": "Elsewhere",
    }
    result = provider_for(FakeTicker(info=info)).get_info("ABC")

    assert result == SecurityInfo(
        ticker="ABC",
        name="Acme Corp",
        quote_type="EQUITY",
        currency="USD",
        exchange="NMS",
        exchange_name="NasdaqGS",
    )


def test_info_falls_back_to_short_name():
    result = provider_for(FakeTicker(info={"shortName": "Acme", "quoteType": "ETF"})).get_info("A")

    assert result.name == "Acme"


def test_missing_info_fields_stay_none_and_nothing_is_assumed():
    result = provider_for(FakeTicker(info={"shortName": "Acme", "currency": ""})).get_info("ABC")

    assert result.quote_type is None
    assert result.currency is None
    assert result.exchange is None
    assert result.exchange_name is None


def test_non_string_info_values_are_treated_as_missing():
    result = provider_for(
        FakeTicker(info={"shortName": "Acme", "currency": 840, "exchange": ["NMS"]})
    ).get_info("ABC")

    assert result.currency is None
    assert result.exchange is None


@pytest.mark.parametrize("info", [{}, {"trailingPegRatio": None}, {"exchange": " "}])
def test_info_with_no_identifying_fields_is_an_unknown_ticker(info):
    with pytest.raises(UnknownTicker, match="ZZZZ"):
        provider_for(FakeTicker(info=info)).get_info("ZZZZ")


def test_non_dict_info_is_provider_unavailable():
    with pytest.raises(ProviderUnavailable):
        provider_for(FakeTicker(info=None)).get_info("ABC")


def test_info_errors_map_to_typed_errors():
    with pytest.raises(RateLimited):
        provider_for(FakeTicker(error=yf_exceptions.YFRateLimitError())).get_info("ABC")
    with pytest.raises(ProviderUnavailable):
        provider_for(FakeTicker(error=OSError("offline"))).get_info("ABC")


def test_get_info_rejects_empty_ticker():
    with pytest.raises(ValueError, match="ticker"):
        provider_for(FakeTicker(info={})).get_info(" ")


@pytest.mark.live
def test_live_yahoo_fetch_returns_complete_series_and_metadata():
    provider = YFinanceProvider()
    series = provider.get_series("SPY", date(2024, 3, 4), date(2024, 3, 8))
    frame = series.to_frame()

    assert len(series) == 5
    assert (frame["adj_close"] <= frame["close"] + 1e-9).all()
    info = provider.get_info("SPY")
    assert info.quote_type == "ETF"
    assert info.currency == "USD"
