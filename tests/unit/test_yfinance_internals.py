"""Regressions that run the real yfinance code against a fake HTTP layer.

`YfData.get` is replaced, so yfinance's own parsing and error handling run end to end while no
request leaves the machine. Every response body below is invented; none is real Yahoo data.
"""

import json
from datetime import UTC, date, datetime

import pytest
import yfinance as yf
from curl_cffi.requests.exceptions import HTTPError
from yfinance.data import YfData
from yfinance.exceptions import YFRateLimitError

from copilot.market_data.provider import ProviderUnavailable, RateLimited, UnknownTicker
from copilot.market_data.yfinance_provider import YFinanceProvider

SESSIONS = [date(2024, 3, 4), date(2024, 3, 5), date(2024, 3, 6), date(2024, 3, 7)]
CLOSES = [10.0, 11.0, 12.0, 13.0]
ADJ_CLOSES = [8.0, 8.8, 9.6, 10.4]  # deliberately different from the closes


class FakeResponse:
    def __init__(self, status_code=200, body=None, url="https://fake.invalid/"):
        self.status_code = status_code
        self.url = url
        self.text = json.dumps(body if body is not None else {})
        self._body = body if body is not None else {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            error = HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error


def chart_body(adjclose=ADJ_CLOSES, closes=CLOSES):
    # 14:30 UTC is the 09:30 New York open, so each timestamp falls on its session date.
    stamps = [
        int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=UTC).timestamp()) for d in SESSIONS
    ]
    indicators = {
        "quote": [
            {
                "open": closes,
                "high": closes,
                "low": closes,
                "close": closes,
                "volume": [1000] * len(closes),
            }
        ]
    }
    if adjclose is not None:
        indicators["adjclose"] = [{"adjclose": adjclose}]
    meta = {
        "currency": "USD",
        "symbol": "ABC",
        "exchangeName": "NMS",
        "instrumentType": "EQUITY",
        "exchangeTimezoneName": "America/New_York",
        "gmtoffset": -18000,
        "timezone": "EST",
        "validRanges": ["1d", "5d", "1mo", "max"],
        "priceHint": 2,
    }
    result = {"meta": meta, "timestamp": stamps, "indicators": indicators}
    return {"chart": {"result": [result], "error": None}}


def quote_summary_body(**fields):
    return {"quoteSummary": {"result": [{"quoteType": fields}]}}


@pytest.fixture
def yahoo(monkeypatch, tmp_path):
    """Route every yfinance request to `routes`, a dict of URL fragment -> response or error."""
    yf.set_tz_cache_location(str(tmp_path / "tz"))
    routes = {}

    def fake_get(self, url, params=None, timeout=30):
        for fragment, outcome in routes.items():
            if fragment in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return FakeResponse(404, {}, url)

    monkeypatch.setattr(YfData, "get", fake_get)
    return routes


def get_series(ticker="ABC"):
    return YFinanceProvider().get_series(ticker, date(2024, 3, 4), date(2024, 3, 7))


def test_adjusted_closes_reported_by_yahoo_are_kept_apart_from_closes(yahoo):
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body())
    frame = get_series().to_frame()

    assert frame["close"].tolist() == pytest.approx(CLOSES)
    assert frame["adj_close"].tolist() == pytest.approx(ADJ_CLOSES)


def test_a_second_fetch_is_a_fresh_request_not_yfinances_memoized_response(yahoo):
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body())
    first = get_series().to_frame()
    revised = [round(c * 0.5, 2) for c in ADJ_CLOSES]  # e.g. a later split rewrites history
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body(adjclose=revised))
    second = get_series().to_frame()

    assert first["adj_close"].tolist() == pytest.approx(ADJ_CLOSES)
    assert second["adj_close"].tolist() == pytest.approx(revised)


def test_response_without_adjclose_is_rejected_not_copied_from_close(yahoo):
    # yfinance fills a missing adjclose series with the closes; that must not become data.
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body(adjclose=None))

    with pytest.raises(ProviderUnavailable, match="adjusted closes"):
        get_series()


def test_reported_adjusted_closes_equal_to_closes_are_accepted(yahoo):
    # A security with no dividends or splits legitimately has adj_close == close.
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body(adjclose=list(CLOSES)))
    frame = get_series().to_frame()

    assert frame["close"].tolist() == pytest.approx(CLOSES)
    assert frame["adj_close"].tolist() == pytest.approx(CLOSES)


def test_session_with_a_missing_adjusted_close_stays_a_gap(yahoo):
    adjclose = [ADJ_CLOSES[0], ADJ_CLOSES[1], None, ADJ_CLOSES[3]]
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body(adjclose=adjclose))
    series = get_series()
    frame = series.to_frame()

    assert [d.date() for d in frame.index] == [SESSIONS[0], SESSIONS[1], SESSIONS[3]]
    assert frame["close"].tolist() == pytest.approx([CLOSES[0], CLOSES[1], CLOSES[3]])
    assert frame["adj_close"].tolist() == pytest.approx(
        [ADJ_CLOSES[0], ADJ_CLOSES[1], ADJ_CLOSES[3]]
    )


def test_yfinance_state_is_restored_after_each_call(yahoo):
    from yfinance import utils

    parser = utils.parse_quotes
    hide = yf.config.debug.hide_exceptions
    yahoo["/v8/finance/chart/"] = FakeResponse(200, chart_body(adjclose=None))
    with pytest.raises(ProviderUnavailable):
        get_series()

    assert utils.parse_quotes is parser
    assert yf.config.debug.hide_exceptions is hide


def test_rate_limit_during_the_price_request_is_rate_limited(yahoo):
    yahoo["/v8/finance/chart/"] = YFRateLimitError()

    with pytest.raises(RateLimited):
        get_series()


def test_info_http_outage_is_provider_unavailable_not_unknown_ticker(yahoo):
    # By default yfinance logs the failure and returns an empty info dict.
    yahoo["/v10/finance/quoteSummary/"] = FakeResponse(500, {})
    yahoo["/v7/finance/quote"] = FakeResponse(500, {})

    with pytest.raises(ProviderUnavailable):
        YFinanceProvider().get_info("ABC")


def test_info_failure_of_the_second_request_is_still_an_outage(yahoo):
    yahoo["/v10/finance/quoteSummary/"] = FakeResponse(200, quote_summary_body(quoteType="ETF"))
    yahoo["/v7/finance/quote"] = FakeResponse(503, {})

    with pytest.raises(ProviderUnavailable):
        YFinanceProvider().get_info("ABC")


def test_info_rate_limit_is_rate_limited(yahoo):
    yahoo["/v10/finance/quoteSummary/"] = YFRateLimitError()

    with pytest.raises(RateLimited):
        YFinanceProvider().get_info("ABC")


def test_info_not_found_response_is_an_unknown_ticker(yahoo):
    yahoo["/v10/finance/quoteSummary/"] = FakeResponse(404, {})

    with pytest.raises(UnknownTicker):
        YFinanceProvider().get_info("ZZZZ")


def test_info_answered_with_no_listing_is_an_unknown_ticker(yahoo):
    yahoo["/v10/finance/quoteSummary/"] = FakeResponse(200, {"quoteSummary": {"result": []}})
    yahoo["/v7/finance/quote"] = FakeResponse(200, {"quoteResponse": {"result": []}})
    yahoo["/ws/fundamentals-timeseries/"] = FakeResponse(200, {})

    with pytest.raises(UnknownTicker):
        YFinanceProvider().get_info("ZZZZ")


def test_info_fields_flow_through_the_real_parser(yahoo):
    yahoo["/v10/finance/quoteSummary/"] = FakeResponse(
        200,
        {
            "quoteSummary": {
                "result": [
                    {
                        "quoteType": {
                            "quoteType": "ETF",
                            "exchange": "PCX",
                            "longName": "Synthetic Fund",
                        },
                        "summaryDetail": {"currency": "USD"},
                    }
                ]
            }
        },
    )
    yahoo["/v7/finance/quote"] = FakeResponse(200, {"quoteResponse": {"result": []}})
    yahoo["/ws/fundamentals-timeseries/"] = FakeResponse(200, {})
    info = YFinanceProvider().get_info("ABC")

    assert (info.quote_type, info.exchange, info.name, info.currency) == (
        "ETF",
        "PCX",
        "Synthetic Fund",
        "USD",
    )
