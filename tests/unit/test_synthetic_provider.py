from datetime import date

import numpy as np
import pandas as pd
import pytest

from copilot.domain import Holding
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import MarketDataProvider, PriceSeries
from copilot.market_data.synthetic_provider import (
    REFERENCE_START,
    SAMPLE_PORTFOLIOS,
    SUPPORTED_TICKERS,
    SYNTHETIC_SOURCE,
    UNIVERSE,
    SyntheticProvider,
    UnsupportedTickerError,
    target_correlation,
)

LONG_START, LONG_END = date(2012, 1, 3), date(2026, 9, 30)  # about 3,700 sessions
VOL_RELATIVE_TOLERANCE = 0.10  # standard error is about 1% of the volatility at this length
CORRELATION_ABS_TOLERANCE = 0.06  # standard error is about 0.017 at this length


@pytest.fixture(scope="module")
def provider() -> SyntheticProvider:
    return SyntheticProvider()


@pytest.fixture(scope="module")
def returns(provider) -> pd.DataFrame:
    closes = pd.DataFrame(
        {
            t: provider.get_series(t, LONG_START, LONG_END).to_frame()["close"]
            for t in SUPPORTED_TICKERS
        }
    )
    return np.log(closes).diff().dropna()


def close_of(p: SyntheticProvider, ticker, start, end) -> pd.Series:
    return p.get_series(ticker, start, end).to_frame()["close"]


# --- universe ----------------------------------------------------------------------------------


def test_universe_has_about_eight_fictional_demo_tickers():
    assert len(SUPPORTED_TICKERS) == 8
    assert len(set(SUPPORTED_TICKERS)) == 8
    assert all(t.endswith(".DEMO") for t in SUPPORTED_TICKERS)
    assert {"EVCO.DEMO", "IDX.DEMO"} <= set(SUPPORTED_TICKERS)


def test_every_universe_parameter_is_valid():
    for spec in UNIVERSE:
        assert spec.annual_vol > 0
        assert -1 < spec.market_loading < 1
        assert spec.start_price > 0
        Holding(ticker=spec.ticker, shares="1")  # tickers pass the domain ticker rules


def test_target_correlation_matrix_is_a_valid_correlation_matrix():
    matrix = np.array(
        [[target_correlation(a, b) for b in SUPPORTED_TICKERS] for a in SUPPORTED_TICKERS]
    )
    assert np.allclose(np.diag(matrix), 1.0)
    assert np.allclose(matrix, matrix.T)
    assert np.linalg.eigvalsh(matrix).min() > 0


# --- determinism -------------------------------------------------------------------------------


def test_same_seed_gives_identical_series():
    window = (date(2024, 1, 2), date(2024, 6, 28))
    a = SyntheticProvider(seed=11).get_series("EVCO.DEMO", *window)
    b = SyntheticProvider(seed=11).get_series("EVCO.DEMO", *window)
    assert a == b


def test_different_seed_gives_different_series():
    window = (date(2024, 1, 2), date(2024, 6, 28))
    a = close_of(SyntheticProvider(seed=1), "EVCO.DEMO", *window)
    b = close_of(SyntheticProvider(seed=2), "EVCO.DEMO", *window)
    assert not a.equals(b)


def test_default_seed_is_reproducible():
    window = (date(2024, 1, 2), date(2024, 3, 28))
    a = SyntheticProvider().get_series("IDX.DEMO", *window)
    b = SyntheticProvider().get_series("IDX.DEMO", *window)
    assert a == b


def test_prices_do_not_depend_on_window_or_request_order(provider):
    wide = close_of(provider, "SOFT.DEMO", date(2023, 1, 3), date(2023, 12, 29))
    other = SyntheticProvider()
    other.get_series("BOND.DEMO", date(2020, 1, 2), date(2020, 2, 28))
    narrow = close_of(other, "SOFT.DEMO", date(2023, 6, 1), date(2023, 6, 30))
    pd.testing.assert_series_equal(wide.loc[narrow.index], narrow)


def test_mutating_a_returned_frame_does_not_change_later_reads():
    p = SyntheticProvider(seed=3)
    window = (date(2024, 1, 2), date(2024, 1, 31))
    before = p.get_series("IDX.DEMO", *window).to_frame()
    mutated = p.get_series("IDX.DEMO", *window).to_frame()
    mutated.iloc[:, :] = 0.0
    pd.testing.assert_frame_equal(p.get_series("IDX.DEMO", *window).to_frame(), before)


# --- series shape ------------------------------------------------------------------------------


def test_series_is_labelled_synthetic_and_matches_protocol(provider):
    series = provider.get_series(" evco.demo ", date(2024, 1, 2), date(2024, 1, 31))
    assert isinstance(provider, MarketDataProvider)
    assert isinstance(series, PriceSeries)
    assert series.ticker == "EVCO.DEMO"
    assert series.source == SYNTHETIC_SOURCE
    assert "not real" in series.source


def test_series_has_every_session_with_no_gaps_and_no_adjustment(provider):
    start, end = date(2024, 11, 20), date(2024, 12, 5)  # spans Thanksgiving
    frame = provider.get_series("IDX.DEMO", start, end).to_frame()
    assert [d.date() for d in frame.index] == list(consecutive_sessions(start, end))
    assert date(2024, 11, 28) not in {d.date() for d in frame.index}
    assert frame["close"].equals(frame["adj_close"])
    assert (frame["close"] > 0).all()


def test_first_bar_of_the_reference_range_is_the_start_price(provider):
    first = provider.get_series("EVCO.DEMO", REFERENCE_START, REFERENCE_START).to_frame()
    assert first["close"].iloc[0] == pytest.approx(40.0)


# --- estimates near the set parameters ---------------------------------------------------------


@pytest.mark.parametrize("spec", UNIVERSE, ids=lambda s: s.ticker)
def test_sample_volatility_is_near_the_set_volatility(returns, spec):
    estimated = returns[spec.ticker].std(ddof=1) * np.sqrt(252)
    assert estimated == pytest.approx(spec.annual_vol, rel=VOL_RELATIVE_TOLERANCE)


def test_sample_correlations_are_near_the_set_correlations(returns):
    sample = returns.corr()
    for a in SUPPORTED_TICKERS:
        for b in SUPPORTED_TICKERS:
            if a != b:
                assert sample.loc[a, b] == pytest.approx(
                    target_correlation(a, b), abs=CORRELATION_ABS_TOLERANCE
                )


# --- errors ------------------------------------------------------------------------------------


def test_unsupported_ticker_gives_a_clear_error_listing_supported_tickers(provider):
    with pytest.raises(UnsupportedTickerError, match=r"XXXX\.DEMO") as excinfo:
        provider.get_series("XXXX.DEMO", date(2024, 1, 2), date(2024, 1, 31))
    assert "EVCO.DEMO" in str(excinfo.value)
    assert isinstance(excinfo.value, ValueError)


@pytest.mark.parametrize("ticker", ["AAPL", "", "EVCO", None, 5])
def test_real_or_malformed_tickers_are_unsupported(provider, ticker):
    with pytest.raises(UnsupportedTickerError):
        provider.get_series(ticker, date(2024, 1, 2), date(2024, 1, 31))


def test_start_after_end_is_rejected(provider):
    with pytest.raises(ValueError, match="after end"):
        provider.get_series("IDX.DEMO", date(2024, 2, 1), date(2024, 1, 1))


def test_window_outside_the_synthetic_range_is_rejected_not_extrapolated(provider):
    with pytest.raises(ValueError, match="outside the synthetic data range"):
        provider.get_series("IDX.DEMO", date(2005, 1, 3), date(2005, 2, 1))
    with pytest.raises(ValueError, match="outside the synthetic data range"):
        provider.get_series("IDX.DEMO", date(2024, 1, 2), date(2030, 1, 1))


def test_window_with_no_sessions_is_rejected(provider):
    with pytest.raises(ValueError, match="No XNYS sessions"):
        provider.get_series("IDX.DEMO", date(2024, 1, 6), date(2024, 1, 7))  # a weekend


@pytest.mark.parametrize("seed", [True, 1.5, "7", None])
def test_seed_must_be_an_int(seed):
    with pytest.raises(TypeError):
        SyntheticProvider(seed=seed)


# --- sample portfolios -------------------------------------------------------------------------


@pytest.mark.parametrize("sample", SAMPLE_PORTFOLIOS, ids=lambda s: s.label[:30])
def test_sample_portfolios_use_only_supported_tickers_and_valid_holdings(sample):
    tickers = [t for t, _ in sample.positions]
    assert len(set(tickers)) == len(tickers)
    assert set(tickers) <= set(SUPPORTED_TICKERS)
    assert "synthetic" in sample.label.lower()
    for ticker, shares in sample.positions:
        Holding(ticker=ticker, shares=shares)


def test_concentrated_sample_is_dominated_by_evco(provider):
    sample = SAMPLE_PORTFOLIOS[0]
    day = date(2026, 9, 30)
    values = {
        t: float(provider.get_series(t, day, day).to_frame()["close"].iloc[0]) * float(s)
        for t, s in sample.positions
    }
    assert max(values, key=values.get) == "EVCO.DEMO"
    assert values["EVCO.DEMO"] / sum(values.values()) > 0.4
