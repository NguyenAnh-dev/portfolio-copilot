from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from copilot.market_data.cache import PriceCache
from copilot.market_data.calendar import consecutive_sessions, latest_completed_session
from copilot.market_data.provider import (
    PriceSeries,
    ProviderUnavailable,
    RateLimited,
    SecurityInfo,
    UnknownTicker,
)
from copilot.market_data.service import (
    RANGE_NOT_COVERED,
    STALE_CACHE,
    MarketDataService,
)
from copilot.market_data.synthetic_provider import SyntheticProvider
from copilot.market_data.yfinance_provider import YFinanceProvider

T0 = datetime(2024, 3, 1, 12, 0, tzinfo=UTC)
JAN_START, JAN_END = date(2024, 1, 2), date(2024, 1, 31)


class FakeProvider:
    """Returns synthetic bars on every session; the price level is set per call.

    Optional controls: `first_available`/`last_available` limit the history the provider has,
    `missing` drops individual sessions, and `respond_as` answers for a different ticker.
    """

    def __init__(self):
        self.calls = []
        self.info_calls = []
        self.level = 100.0
        self.error = None
        self.first_available = None
        self.last_available = None
        self.missing = set()
        self.respond_as = None

    def get_series(self, ticker, start, end):
        self.calls.append((ticker, start, end))
        if self.error is not None:
            raise self.error
        if self.first_available is not None:
            start = max(start, self.first_available)
        if self.last_available is not None:
            end = min(end, self.last_available)
        sessions = [s for s in consecutive_sessions(start, end) if s not in self.missing]
        closes = [self.level + i for i in range(len(sessions))]
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=self.respond_as or ticker, source="fake", data=frame)

    def get_info(self, ticker):
        self.info_calls.append(ticker)
        if self.error is not None:
            raise self.error
        name = f"{ticker} Corp {self.level}"
        return SecurityInfo(self.respond_as or ticker, name, "EQUITY", "USD", None, None)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def clock():
    return Clock(T0)


@pytest.fixture
def cache(tmp_path):
    return PriceCache(f"sqlite:///{tmp_path / 'cache.sqlite'}")


@pytest.fixture
def service(provider, cache, clock):
    return MarketDataService(provider, cache, clock=clock)


def one(service, ticker="FAKE", start=JAN_START, end=JAN_END):
    return service.get_series([ticker], start, end)[ticker]


def test_first_request_fetches_and_caches(service, provider, cache):
    result = one(service)
    assert provider.calls == [("FAKE", JAN_START, JAN_END)]
    assert result.warnings == ()
    assert result.fetched_at == T0
    assert cache.load_current("FAKE").fetch_id == result.fetch_id


def test_fresh_covering_cache_is_served_without_a_provider_call(service, provider, clock):
    first = one(service)
    clock.now = T0 + timedelta(hours=12)  # exactly 12 hours is not "more than" 12
    again = one(service)
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id
    assert again.series == first.series


def test_fetch_older_than_12_hours_is_refetched_over_its_full_range(service, provider, clock):
    first = one(service, start=JAN_START, end=JAN_END)
    clock.now = T0 + timedelta(hours=12, seconds=1)
    sub = one(service, start=date(2024, 1, 10), end=date(2024, 1, 20))
    # The refetch covers everything the old fetch did, not just the narrower request.
    assert provider.calls[-1] == ("FAKE", JAN_START, JAN_END)
    assert sub.fetch_id != first.fetch_id


def test_uncovered_range_refetches_the_union_in_one_request(service, provider, cache):
    first = one(service, start=date(2024, 1, 10), end=date(2024, 1, 20))
    wider = one(service, start=JAN_START, end=date(2024, 2, 15))
    assert provider.calls[-1] == ("FAKE", JAN_START, date(2024, 2, 15))
    assert len(provider.calls) == 2
    assert wider.fetch_id != first.fetch_id
    stored = cache.load_current("FAKE")
    assert (stored.requested_start, stored.requested_end) == (JAN_START, date(2024, 2, 15))


def test_extending_one_side_keeps_the_other_side_of_the_cached_range(service, provider):
    one(service, start=JAN_START, end=JAN_END)
    one(service, start=date(2024, 1, 15), end=date(2024, 2, 15))
    assert provider.calls[-1] == ("FAKE", JAN_START, date(2024, 2, 15))


def test_subrange_of_cached_fetch_is_sliced_from_one_fetch(service, provider):
    full = one(service)
    sub = one(service, start=date(2024, 1, 10), end=date(2024, 1, 19))
    assert len(provider.calls) == 1
    assert sub.fetch_id == full.fetch_id
    assert sub.series.first_date == date(2024, 1, 10)
    assert sub.series.last_date == date(2024, 1, 19)
    expected = full.series.to_frame().loc["2024-01-10":"2024-01-19"]
    pd.testing.assert_frame_equal(sub.series.to_frame(), expected, check_freq=False)


def test_refresh_replaces_the_whole_series_after_history_changes(service, provider, clock):
    one(service)
    provider.level = 900.0  # e.g. a new split re-adjusts the entire history
    clock.now = T0 + timedelta(days=1)
    refreshed = one(service)
    frame = refreshed.series.to_frame()
    assert (frame["adj_close"] >= 900.0).all()
    assert len(frame) == len(consecutive_sessions(JAN_START, JAN_END))


def test_extended_range_never_mixes_old_and_new_fetches(service, provider):
    one(service, start=JAN_START, end=JAN_END)
    provider.level = 900.0
    extended = one(service, start=JAN_START, end=date(2024, 2, 15))
    # January bars come from the new fetch too, not from the cached one.
    assert (extended.series.to_frame()["close"] >= 900.0).all()


@pytest.mark.parametrize("error", [RateLimited("slow down"), ProviderUnavailable("down")])
def test_provider_failure_falls_back_to_last_complete_series(service, provider, clock, error):
    first = one(service)
    provider.error = error
    clock.now = T0 + timedelta(days=2)
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert result.series == first.series
    assert [w.code for w in result.warnings] == [STALE_CACHE]
    assert result.warnings[0].ticker == "FAKE"
    assert T0.isoformat() in result.warnings[0].message


def test_fallback_that_does_not_cover_the_request_says_so(service, provider):
    first = one(service, start=date(2024, 1, 10), end=date(2024, 1, 20))
    provider.error = ProviderUnavailable("down")
    result = one(service, start=JAN_START, end=JAN_END)
    assert result.fetch_id == first.fetch_id
    assert [w.code for w in result.warnings] == [STALE_CACHE, RANGE_NOT_COVERED]
    assert result.series.first_date == date(2024, 1, 10)


def test_fallback_without_bars_in_the_request_raises_the_provider_error(service, provider):
    one(service, start=JAN_START, end=JAN_END)
    provider.error = ProviderUnavailable("down")
    with pytest.raises(ProviderUnavailable, match="down"):
        one(service, start=date(2024, 3, 1), end=date(2024, 3, 28))


def test_provider_failure_without_cache_raises_a_clear_error(service, provider, cache):
    provider.error = RateLimited("slow down")
    with pytest.raises(RateLimited, match="slow down"):
        one(service)
    assert cache.load_current("FAKE") is None


def test_failed_refresh_leaves_the_cache_unchanged(service, provider, cache, clock):
    first = one(service)
    provider.error = ProviderUnavailable("down")
    clock.now = T0 + timedelta(days=2)
    one(service)
    current = cache.load_current("FAKE")
    assert current.fetch_id == first.fetch_id
    assert current.fetched_at == T0


def test_unknown_ticker_is_raised_even_with_a_cached_series(service, provider, clock):
    one(service)
    provider.error = UnknownTicker("gone")
    clock.now = T0 + timedelta(days=2)
    with pytest.raises(UnknownTicker):
        one(service)


def test_provider_returning_another_ticker_is_rejected(service, provider, cache):
    original = provider.get_series
    provider.get_series = lambda ticker, start, end: original("OTHER", start, end)
    with pytest.raises(ProviderUnavailable, match="OTHER"):
        one(service)
    assert cache.load_current("FAKE") is None
    assert cache.load_current("OTHER") is None


def test_each_ticker_has_its_own_fetch(service, provider):
    result = service.get_series(["AAA", "BBB"], JAN_START, JAN_END)
    assert set(result) == {"AAA", "BBB"}
    assert result["AAA"].fetch_id != result["BBB"].fetch_id
    assert result["AAA"].series.ticker == "AAA"


def test_invalid_requests(service):
    with pytest.raises(ValueError, match="after"):
        service.get_series(["FAKE"], JAN_END, JAN_START)
    with pytest.raises(TypeError):
        service.get_series("FAKE", JAN_START, JAN_END)


def test_cached_request_with_no_bars_is_an_error(service):
    one(service, start=JAN_START, end=JAN_END)
    with pytest.raises(ValueError, match="no cached FAKE bars"):
        one(service, start=date(2024, 1, 13), end=date(2024, 1, 15))  # weekend and MLK Day


def test_clock_must_be_timezone_aware(provider, cache):
    service = MarketDataService(provider, cache, clock=lambda: datetime(2024, 3, 1))
    with pytest.raises(ValueError, match="timezone-aware"):
        one(service)


def test_info_is_cached_and_refreshed_after_12_hours(service, provider, cache, clock):
    first = service.get_info("FAKE")
    assert first.info.name == "FAKE Corp 100.0"
    assert first.warnings == ()
    assert cache.load_info("FAKE").info == first.info

    clock.now = T0 + timedelta(hours=12)
    assert service.get_info("FAKE") == first
    assert provider.info_calls == ["FAKE"]

    provider.level = 200.0
    clock.now = T0 + timedelta(hours=12, seconds=1)
    refreshed = service.get_info("FAKE")
    assert refreshed.info.name == "FAKE Corp 200.0"
    assert refreshed.fetched_at == clock.now


def test_info_falls_back_to_cache_on_provider_failure(service, provider, clock):
    first = service.get_info("FAKE")
    provider.error = RateLimited("slow down")
    clock.now = T0 + timedelta(days=1)
    result = service.get_info("FAKE")
    assert result.info == first.info
    assert [w.code for w in result.warnings] == [STALE_CACHE]


def test_info_failure_without_cache_raises(service, provider):
    provider.error = ProviderUnavailable("down")
    with pytest.raises(ProviderUnavailable):
        service.get_info("FAKE")


def test_info_needs_a_provider_that_reports_it(cache, clock):
    service = MarketDataService(SyntheticProvider(), cache, clock=clock)
    with pytest.raises(TypeError, match="does not provide security info"):
        service.get_info("EVCO.DEMO")


def test_demo_provider_works_through_the_cache_offline(cache, clock):
    provider = SyntheticProvider()
    service = MarketDataService(provider, cache, clock=clock)
    result = service.get_series(["EVCO.DEMO", "IDX.DEMO"], JAN_START, JAN_END)
    direct = provider.get_series("EVCO.DEMO", JAN_START, JAN_END)
    assert result["EVCO.DEMO"].series == direct
    assert result["IDX.DEMO"].warnings == ()


# --- Coverage is judged from the bars held, not the range asked for (review issue 1) ---

JAN_31_CLOSE = datetime(2024, 1, 31, 21, 0, tzinfo=UTC)  # 16:00 New York


def test_delayed_endpoint_is_fetched_once_it_is_published(service, provider, clock):
    clock.now = JAN_31_CLOSE + timedelta(minutes=5)
    provider.last_available = date(2024, 1, 30)  # the provider lags behind the close
    first = one(service)
    assert first.series.last_date == date(2024, 1, 30)

    clock.now += timedelta(minutes=5)
    provider.last_available = None
    latest = one(service, start=date(2024, 1, 31), end=date(2024, 1, 31))
    assert len(provider.calls) == 2
    assert provider.calls[-1] == ("FAKE", JAN_START, JAN_END)
    assert latest.fetch_id != first.fetch_id
    assert latest.series.last_date == date(2024, 1, 31)


def test_session_not_yet_closed_does_not_trigger_a_refetch(service, provider, clock):
    clock.now = datetime(2024, 1, 31, 15, 0, tzinfo=UTC)  # before the Jan 31 close
    provider.last_available = date(2024, 1, 30)
    first = one(service)
    clock.now += timedelta(minutes=5)
    again = one(service)
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id


def test_request_ending_on_a_holiday_is_covered_by_the_prior_session(service, provider):
    # 2024-01-13/14 are a weekend and 2024-01-15 is Martin Luther King Jr. Day.
    first = one(service, start=JAN_START, end=date(2024, 1, 15))
    assert first.series.last_date == date(2024, 1, 12)
    again = one(service, start=JAN_START, end=date(2024, 1, 15))
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id


def test_internal_gap_is_kept_and_does_not_trigger_a_refetch(service, provider):
    provider.missing = {date(2024, 1, 10)}
    first = one(service)
    again = one(service)
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id
    index = again.series.to_frame().index
    assert pd.Timestamp("2024-01-10") not in index
    assert len(index) == len(consecutive_sessions(JAN_START, JAN_END)) - 1


def test_truncated_response_is_refetched_on_the_next_request(service, provider):
    provider.last_available = date(2024, 1, 25)  # Jan 26..31 had already closed at T0
    first = one(service)
    assert first.series.last_date == date(2024, 1, 25)
    provider.last_available = None
    again = one(service)
    assert len(provider.calls) == 2
    assert again.fetch_id != first.fetch_id
    assert again.series.last_date == JAN_END


def test_fallback_after_truncated_response_reports_the_missing_sessions(service, provider):
    provider.last_available = date(2024, 1, 25)
    first = one(service)
    provider.error = ProviderUnavailable("down")
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert [w.code for w in result.warnings] == [STALE_CACHE, RANGE_NOT_COVERED]
    assert "2024-01-25" in result.warnings[1].message


def test_history_before_the_first_bar_is_not_asked_for_again(service, provider, clock):
    provider.first_available = date(2024, 1, 10)  # e.g. a listing on Jan 10
    first = one(service)
    again = one(service)
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id
    # A fallback still says the bars do not reach back to the requested start.
    provider.error = ProviderUnavailable("down")
    clock.now = T0 + timedelta(days=1)
    result = one(service)
    assert [w.code for w in result.warnings] == [STALE_CACHE, RANGE_NOT_COVERED]


def test_fallback_without_missing_completed_sessions_has_no_range_warning(service, provider, clock):
    clock.now = datetime(2024, 2, 1, 12, 0, tzinfo=UTC)  # Feb 1 has not closed yet
    one(service)
    provider.error = ProviderUnavailable("down")
    result = one(service, start=JAN_START, end=date(2024, 2, 5))
    assert [w.code for w in result.warnings] == [STALE_CACHE]


# --- Invalid provider responses use the cached fallback (review issue 2) ---


def test_wrong_ticker_series_falls_back_to_the_cached_series(service, provider, cache, clock):
    first = one(service)
    provider.respond_as = "OTHER"
    clock.now = T0 + timedelta(days=1)
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert result.series == first.series
    assert [w.code for w in result.warnings] == [STALE_CACHE]
    assert "OTHER" in result.warnings[0].message
    assert cache.load_current("FAKE").fetch_id == first.fetch_id
    assert cache.load_current("OTHER") is None


def test_wrong_ticker_info_falls_back_to_the_cached_info(service, provider, cache, clock):
    first = service.get_info("FAKE")
    provider.respond_as = "OTHER"
    provider.level = 200.0
    clock.now = T0 + timedelta(days=1)
    result = service.get_info("FAKE")
    assert result.info == first.info
    assert [w.code for w in result.warnings] == [STALE_CACHE]
    assert cache.load_info("FAKE").info == first.info
    assert cache.load_info("OTHER") is None


def test_wrong_ticker_info_without_cache_raises(service, provider, cache):
    provider.respond_as = "OTHER"
    with pytest.raises(ProviderUnavailable, match="OTHER"):
        service.get_info("FAKE")
    assert cache.load_info("FAKE") is None


def test_bars_outside_the_requested_range_fall_back_to_the_cache(service, provider, clock):
    first = one(service)
    original = provider.get_series
    provider.get_series = lambda ticker, start, end: original(ticker, date(2023, 12, 1), end)
    clock.now = T0 + timedelta(days=1)
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert [w.code for w in result.warnings] == [STALE_CACHE]


def test_bars_outside_the_requested_range_without_cache_raise(service, provider, cache):
    original = provider.get_series
    provider.get_series = lambda ticker, start, end: original(ticker, date(2023, 12, 1), end)
    with pytest.raises(ProviderUnavailable, match="outside the requested"):
        one(service)
    assert cache.load_current("FAKE") is None


def test_non_series_response_falls_back_to_the_cache(service, provider, clock):
    first = one(service)
    provider.get_series = lambda ticker, start, end: None
    clock.now = T0 + timedelta(days=1)
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert [w.code for w in result.warnings] == [STALE_CACHE]


def test_invalid_request_errors_are_raised_even_with_a_cache(service, provider, clock):
    one(service)
    provider.error = ValueError("outside the provider's range")
    clock.now = T0 + timedelta(days=1)
    with pytest.raises(ValueError, match="outside the provider's range"):
        one(service)


# --- A bar fetched before its session closed is never cached as a close (review 2, issue 1) ---

JAN_31_10AM_NEW_YORK = datetime(2024, 1, 31, 15, 0, tzinfo=UTC)
JAN_31_405PM_NEW_YORK = datetime(2024, 1, 31, 21, 5, tzinfo=UTC)


class IntradayYahooTicker:
    """Synthetic yfinance responses whose Jan 31 bar moves until the session closes."""

    def __init__(self):
        self.jan_31_close = 100.0
        self.history_calls = 0

    def history(self, **kwargs):
        self.history_calls += 1
        index = pd.DatetimeIndex(["2024-01-29", "2024-01-30", "2024-01-31"])
        closes = [90.0, 95.0, self.jan_31_close]
        return pd.DataFrame(
            {
                "Open": 1.0,
                "High": 1.0,
                "Low": 1.0,
                "Close": closes,
                "Adj Close": closes,
                "Volume": 100,
            },
            index=index.tz_localize("America/New_York"),
        )

    def get_info(self):
        raise AssertionError("not used")


def test_pre_close_yahoo_bar_is_refreshed_after_the_close(cache, clock):
    yahoo = IntradayYahooTicker()
    service = MarketDataService(
        YFinanceProvider(ticker_factory=lambda symbol: yahoo), cache, clock=clock
    )
    clock.now = JAN_31_10AM_NEW_YORK
    early = one(service, start=date(2024, 1, 29), end=date(2024, 1, 31))
    assert early.series.last_date == date(2024, 1, 30)
    assert cache.load_current("FAKE").series.last_date == date(2024, 1, 30)

    clock.now = JAN_31_405PM_NEW_YORK
    yahoo.jan_31_close = 150.0  # the final closing price
    final = one(service, start=date(2024, 1, 31), end=date(2024, 1, 31))
    assert yahoo.history_calls == 2
    assert final.fetch_id != early.fetch_id
    assert final.series.to_frame()["close"].tolist() == [150.0]
    assert final.warnings == ()


def test_pre_close_bar_is_not_stored_and_does_not_cause_refetches(service, provider, cache, clock):
    clock.now = JAN_31_10AM_NEW_YORK  # the fake provider returns a bar for today as well
    first = one(service)
    assert first.series.last_date == date(2024, 1, 30)
    assert cache.load_fetch("FAKE", first.fetch_id).series.last_date == date(2024, 1, 30)
    clock.now += timedelta(minutes=30)
    again = one(service)
    assert len(provider.calls) == 1
    assert again.fetch_id == first.fetch_id


def test_fallback_after_the_close_never_serves_a_pre_close_price(service, provider, clock):
    clock.now = JAN_31_10AM_NEW_YORK
    first = one(service)
    provider.error = ProviderUnavailable("down")
    clock.now = JAN_31_405PM_NEW_YORK
    result = one(service)
    assert result.fetch_id == first.fetch_id
    assert pd.Timestamp("2024-01-31") not in result.series.to_frame().index
    assert [w.code for w in result.warnings] == [STALE_CACHE, RANGE_NOT_COVERED]


def test_request_for_only_the_open_session_is_an_error_and_stores_nothing(
    service, provider, cache, clock
):
    clock.now = JAN_31_10AM_NEW_YORK
    with pytest.raises(ValueError, match="no completed FAKE sessions"):
        one(service, start=date(2024, 1, 31), end=date(2024, 1, 31))
    assert len(provider.calls) == 1
    assert cache.load_current("FAKE") is None


# --- A provisional bar is treated exactly like a missing one (review 3) ---


def provisional_series(start=JAN_START, end=JAN_END):
    sessions = consecutive_sessions(start, end)
    closes = [100.0 + i for i in range(len(sessions))]
    frame = pd.DataFrame({"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions))
    return PriceSeries(ticker="FAKE", source="fake", data=frame)


@pytest.mark.parametrize("origin", ["missing", "provisional_from_provider", "provisional_in_cache"])
def test_jan_31_before_close_is_never_used_as_its_close(service, provider, cache, clock, origin):
    clock.now = JAN_31_10AM_NEW_YORK
    if origin == "missing":
        provider.last_available = date(2024, 1, 30)
        one(service)
    elif origin == "provisional_from_provider":
        one(service)  # the fake provider's response includes a Jan 31 bar
    else:  # written straight to the cache, bypassing the service's write-side rule
        cache.store(provisional_series(), JAN_START, JAN_END, JAN_31_10AM_NEW_YORK)
    calls_before_close = len(provider.calls)

    # After the close, while the provider has not yet published the closing bar.
    clock.now = JAN_31_405PM_NEW_YORK
    provider.last_available = date(2024, 1, 30)
    lagging = one(service)
    assert len(provider.calls) == calls_before_close + 1
    assert lagging.series.last_date == date(2024, 1, 30)

    # Once the closing bar is published it is fetched and served.
    provider.last_available = None
    provider.level = 500.0
    final = one(service)
    assert len(provider.calls) == calls_before_close + 2
    assert final.series.last_date == JAN_END
    assert final.series.to_frame()["close"].iloc[-1] >= 500.0


def test_cached_provisional_bar_is_not_served_before_the_close(service, provider, cache, clock):
    cache.store(provisional_series(), JAN_START, JAN_END, JAN_31_10AM_NEW_YORK)
    clock.now = JAN_31_10AM_NEW_YORK + timedelta(minutes=30)
    result = one(service)
    assert provider.calls == []  # Jan 2..30 are cached, and Jan 31 is not needed yet
    assert result.series.last_date == date(2024, 1, 30)


def test_fallback_skips_a_cached_provisional_bar(service, provider, cache, clock):
    stored = cache.store(provisional_series(), JAN_START, JAN_END, JAN_31_10AM_NEW_YORK)
    provider.error = ProviderUnavailable("down")
    clock.now = JAN_31_405PM_NEW_YORK
    result = one(service)
    assert result.fetch_id == stored.fetch_id
    assert result.series.last_date == date(2024, 1, 30)
    assert [w.code for w in result.warnings] == [STALE_CACHE, RANGE_NOT_COVERED]


def test_cached_fetch_of_only_provisional_bars_counts_as_no_cache(service, provider, cache, clock):
    jan_31 = date(2024, 1, 31)
    cache.store(provisional_series(jan_31, jan_31), jan_31, jan_31, JAN_31_10AM_NEW_YORK)
    provider.error = ProviderUnavailable("down")
    clock.now = JAN_31_405PM_NEW_YORK
    with pytest.raises(ProviderUnavailable):
        one(service, start=jan_31, end=jan_31)


def test_every_bar_the_service_stores_had_closed_when_fetched(service, provider, cache, clock):
    fetch_ids = []
    for now in [JAN_31_10AM_NEW_YORK, JAN_31_405PM_NEW_YORK]:
        clock.now = now
        fetch_ids.append(one(service, start=JAN_START, end=date(2024, 2, 2)).fetch_id)
    assert len(set(fetch_ids)) == 2  # the close made Jan 31 needed, so it was refetched
    for fetch_id in fetch_ids:
        fetch = cache.load_fetch("FAKE", fetch_id)
        assert fetch.series.last_date == latest_completed_session(fetch.fetched_at)
