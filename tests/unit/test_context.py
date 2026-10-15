"""Task 3.9 (stage 1): base_portfolio_hash, scenario_id / scenario_hash and AnalysisContext,
returned by every engine entry point (PLAN section 5, "Analysis context and versioning" and
"Application interfaces"; section 6, data rules 3-5; section 7, tool envelope).

Interface these tests encode (revision 3; Q2/Q8 formats, Q8's exact serialization, Q4, Q5 with
its keyword-only benchmark=None extension, Q6, Q7, Q9 and Q14's 10**1000 guard approved by the
user; the corrected Q14 explanation, regression L1 and the revision-4 comparison integration
tests M1-M5 plus the G6 comparison case await approval)
------------------------------------------------------------------------------------------------
    base_portfolio_hash(holdings) -> str                          # copilot.engine.context
    MAX_HASHABLE_SHARES_EXPONENT = 1000  (shares must be < 10**1000; Q14)
                                                                  # copilot.engine.context
    simulate(holdings, trades, series, start, end, session, *, benchmark=None)
                                       # copilot.engine.reallocation, extended (Q5; tests in
                                       # tests/unit/test_reallocation_benchmark.py)
    DataVersion(ticker, fetch_id, source, fetched_at)             # copilot.engine.context
    AnalysisContext(context_id, data_version, valuation_session,  # copilot.engine.context
                    performance_window, risk_window, benchmark, assumptions)
    EngineResult(base_portfolio_hash, scenarios, context, result, warnings)
                                                                  # copilot.engine.context
    run_valuation(holdings, series, *, benchmark, now) -> EngineResult[Valuation]
    run_analysis(holdings, series, *, benchmark, lookback_years, now) -> EngineResult[Analysis]
    run_comparison(holdings, series, *, benchmark, lookback_years, now)
                                                             -> EngineResult[Comparison]
    run_reallocation(holdings, trades, series, *, benchmark, lookback_years, now,
                     scenario_number=1) -> EngineResult[Reallocation]
                                                                  # copilot.engine.analysis
    Analysis(valuation, risk, performance, concentration, coverage)
                                                                  # copilot.engine.analysis

* `series`: a mapping ticker -> `VersionedSeries` (what `MarketDataService.get_series` returns),
  so each series carries its `fetch_id`, `fetched_at` and data warnings. The engine does no I/O.
* `scenarios`: a dict scenario_id -> scenario_hash. `warnings`: tuple of `EngineWarning`.
* `Valuation`, `Comparison`, `Reallocation`, `Risk`, `Performance`, `Concentration`,
  `RiskWindow`, `PerformanceWindow`, `TickerCoverage`: the approved Task 3.2-3.8 types, unchanged.

Decisions (Q2/Q8 formats, Q4, Q5, Q6, Q7, Q9 approved; the rest recommended, pending approval)
-----------------------------------------------------------------------------------------------
Q1 Scope. Task 3.9 adds the four entry points the plan lists in section 5 ("engine.valuation,
   engine.analyze, engine.compare, engine.simulate, each returning results, the base and scenario
   hashes, AnalysisContext, and warnings"), one per tool. They assemble the approved Task 3.2-3.8
   functions; no formula changes. Hashes and types live in `copilot.engine.context` (the module the
   plan lists); the entry points live in a new `copilot.engine.analysis`, named `run_*` so they do
   not clash with the existing `valuation()`, `compare()` and `simulate()`.
Q2 Base hash. base_portfolio_hash = SHA-256 (lowercase hex) of the UTF-8 compact JSON
       {"v":1,"holdings":[[ticker,"p/q"], ...]}     (separators "," and ":", no spaces)
   with holdings sorted by ticker and shares as the exact reduced fraction p/q (always with "/q",
   so 20 is "20/1" and 1.5 is "3/2"). Only tickers and shares count: ids, portfolio_id and
   timestamps do not, so re-saving the same shares is not an edit, and "1.5" and "1.50" are the
   same holding. Holding order does not count. An empty portfolio has a hash (deleting every
   holding must make earlier results stale). Duplicate tickers raise ValueError. "v":1 versions
   the format, so a future change is explicit.
Q3 Scenario hash. The same function of the holdings actually analyzed. For "current" it equals
   the base hash. For a reallocation it is the hash of the after positions (exact Fraction shares,
   e.g. 125/28 bought shares). It depends only on the resulting holdings, not on the trades, so a
   round trip that restores the holdings has the base hash.
Q4 Scenario ids. "current" always; a reallocation adds "realloc:<n>" where n is
   `scenario_number` (int >= 1, not bool, default 1). The engine is stateless, so the counter
   that makes a follow-up "realloc:2" (eval case 13) belongs to the tool layer (Task 5.1).
Q5 Benchmark involvement (shared benchmark alignment APPROVED). Every entry point takes the
   benchmark and treats it as an involved ticker: the valuation session is chosen over holdings +
   buy tickers + benchmark (data rule 5), and the risk and performance windows of analysis,
   comparison AND reallocation are computed over the same set. So for one lookback and one data
   version, analysis and comparison share one context_id, and a benchmark gap is disclosed the same
   way everywhere. Tests C7, C8 and C13 depend on this.
   `simulate()` extension (approved): a KEYWORD-ONLY
   `benchmark: str | None = None`.
     * None (the default, and omitting it): exactly today's behaviour; the approved Task 3.8 tests
       and test file are not changed.
     * A ticker: appended to the involved tickers of the ONE existing align() call and the ONE
       existing performance_window() call (held tickers in holding order, then buy tickers in
       trade order, then the benchmark if not already listed), so before and after still share one
       alignment and one performance window, and the benchmark's gaps or late start shorten both.
       It is never a position: it gets no price lookup, weight, risk contribution or concentration
       entry, and no new warning code (its window warnings come from align()/performance_window()).
     * A benchmark with no series raises DataUnavailable naming it (today a missing series would be
       silently skipped by the window step).
   `run_reallocation` passes its benchmark through this argument.
Q6 Window from lookback. `lookback_years` in {1, 3, 5} (int, not bool). end = the valuation
   session; requested start = the same calendar date `lookback_years` earlier, with Feb 29 ->
   Feb 28. align() and performance_window() then apply their own rules (start moves forward to a
   session, late history shortens with WINDOW_SHORTENED). The plan's "2023-09-28 - 2026-09-28"
   example for 3y matches this rule.
Q7 Clock. `now` is required (no default), so identical arguments always give identical ids. It
   matters only through the valuation session: two clocks inside the same session give identical
   results. A naive `now` raises ValueError (from `latest_completed_session`).
Q8 AnalysisContext fields (format approved; the serialization below is the exact specification):
     context_id          SHA-256 hex of the canonical context text (below)
     data_version        tuple of DataVersion for every INVOLVED ticker, sorted by ticker; series
                         passed for other tickers are ignored and not listed
     valuation_session   date
     performance_window  PerformanceWindow or None (valuation; or performance unavailable)
     risk_window         RiskWindow or None (valuation)
     benchmark           str
     assumptions         tuple of str (Q9)
   Holdings and shares are NOT in the context (that is what the base and scenario hashes are for),
   so two portfolios with the same tickers, dates and data share a context_id.
   Canonical context text (exact serialization, approved):
     context_id = sha256(text.encode("utf-8")).hexdigest(), lowercase, where
     text = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)   (no sort_keys) and
     payload is a dict with exactly these keys IN THIS ORDER:
       "v"                   1
       "data_version"        [[ticker, fetch_id, source, fetched_at], ...] sorted by ticker
       "valuation_session"   "YYYY-MM-DD"
       "performance_window"  ["YYYY-MM-DD" start, "YYYY-MM-DD" end, sessions (int)] or null
       "risk_window"         ["YYYY-MM-DD" start, "YYYY-MM-DD" end, observations (int)] or null
       "benchmark"           ticker
       "assumptions"         [sentence, ...] in context order
     fetched_at is the instant in UTC with fixed microseconds:
       fetched_at.astimezone(UTC).isoformat(timespec="microseconds")
       -> "2024-05-23T20:30:00.000000+00:00"
     so the same instant in any timezone serializes identically, and a naive fetched_at raises
     ValueError naming fetched_at and the ticker. DataVersion.fetched_at holds that UTC datetime.
     Non-ASCII text is escaped as \\uXXXX by ensure_ascii. Integers are JSON integers.
   Pinned in P1-P3; equivalent timezones in Z1-Z6.
Q9 Assumption sentences (exact text for approval; <s> is the valuation session's ISO date):
     VALUED   "Holdings are valued at the raw close on <s>."
     CONSTANT "Hypothetical: today's weights, held constant and rebalanced daily."
     NO_COSTS "No fees, taxes or slippage are included."          (the existing 3.8 constant)
     LEGS     "Both legs of every trade are valued at the raw close on <s>."   (existing 3.8 text)
   run_valuation: (VALUED,). run_analysis and run_comparison: (VALUED, CONSTANT, NO_COSTS).
   run_reallocation: (VALUED, CONSTANT, NO_COSTS, LEGS). `Reallocation.assumptions` is unchanged.
Q10 Result warnings, in this order: the involved series' data warnings (STALE_CACHE,
   RANGE_NOT_COVERED) as EngineWarning(code, message), in data_version order; then the valuation
   session's warning; then align(); then performance_window(). Metric-level warnings stay on their
   objects (`Risk.warnings`, `Comparison.warnings`) as approved. For reallocation the align() and
   performance_window() warnings are `Reallocation.warnings`, unchanged.
Q11 Analysis.coverage is align()'s per-ticker coverage over the involved tickers (holdings in
   holding order, then buy tickers, then the benchmark if not already listed), for the coverage
   panel (Task 4.3). Portfolio risk, performance and concentration use the holdings only.
Q12 Errors. No holdings: ValueError (Task 5.1 maps it to NO_HOLDINGS). A missing series for any
   involved ticker: DataUnavailable naming it, before anything else is computed. A mapping key that
   differs from its series' ticker: ValueError. Bad lookback or scenario_number: ValueError. Errors
   of the approved functions (InsufficientHistory, DataUnavailable for an old session, NotHeld,
   InvalidAmount) propagate unchanged.
Q13 Inputs are only read: saved holdings are never modified (the plan's "a test asserts this").
Q14 Pre-conversion size guard (10**1000 guard approved; corrected explanation awaiting approval).
   An exact Fraction of a programmatic share count such as Decimal("1E+999999999999999999") needs
   10**18 digits, so hashing it would not finish. The hash therefore refuses shares >= 10**1000
   (MAX_HASHABLE_SHARES_EXPONENT = 1000) with ValueError naming the ticker and "10**1000", BEFORE
   any Fraction or int of the shares is built:
     * Decimal shares: decided from `shares.adjusted()` alone (the exponent of the leading digit,
       read from the digit tuple and exponent; no arithmetic, no context precision):
       adjusted() >= 1000 is refused, adjusted() <= 999 is hashed. Exact for every Decimal.
     * Fraction shares (reallocation after positions): numerator >= denominator * 10**1000 is
       refused (both are already in memory, so the comparison is bounded).
   Why 10**1000. It never refuses a holding the engine can value: valuation() needs
   shares x price < 2**1024 with price >= 2**-1074 (the smallest positive float64), so valued
   shares are < 2**2098 = 10**631.56 < 10**1000. The guard bounds MAGNITUDE only.
   Digit bound (corrected in revision 3). Only VALIDATED SAVED Decimal holdings have a bounded p/q
   text: at most 6 decimal places and < 10**1000, so the reduced numerator is < 10**1006 (at most
   1,006 digits) and the denominator divides 10**6. That bound does NOT cover the exact Fraction
   shares a reallocation produces: their numerators and denominators grow with the digits of the
   trade amounts, which have no length limit (Task 3.8). Fraction "0." + "5" * 5000 gives after
   shares with a 5,000-digit numerator and 4,999-digit denominators (L1), well past Python's
   4,300-digit int-to-str limit, while their magnitudes (about 8.9 and 5.0 shares) pass the guard.
   So the canonical p/q text must be produced exactly WITHOUT `str(int)` hitting that limit and
   WITHOUT `sys.set_int_max_str_digits` (process-wide, so forbidden), without rounding, and without
   any new limit on trade amounts. Proposed approach: decimal digits via
   `format(Decimal(n), "f")`, which is exact for any int and not subject to the limit (checked: the
   same digits as the closed forms below under the default limit of 4300).
   Work for an accepted saved value is bounded by the size of the Decimal already in memory: a
   long coefficient such as 1 followed by 20000 zeros at exponent -20000 (= 1) is hashed as "1/1"
   without expanding anything new. The guard is in the shared hash function, so it applies to
   base_portfolio_hash and to scenario hashes. Boundary tests G1-G5; direct timeout regression G6
   (child process); long reallocation fraction L1 (child process, default int-string limit).

How the numbers are built, so every expectation can be checked by hand
-----------------------------------------------------------------------
* `T` is every XNYS session from 2023-01-03 to 2024-05-23 (350 sessions, index k = 0..349).
  2023-05-23 is k = 97; 2024-01-02 is k = 250; 2024-05-01 is k = 333.
* Bars on every session of T unless stated. RAW close constant per ticker (A 250, B 400, C 560,
  X 500, Y 500). ADJUSTED close 100 at k = 0, then x(1 + amp) on odd k, x(1 - amp) on even k
  (A 1%, B 0.5%, C 2%, X 1%, Y 1%), computed through any missing bar. All tickers move in step.
* NOW = 2024-05-23 21:00 UTC; the close is 16:00 EDT = 20:00 UTC, so the latest completed session
  is 2024-05-23. Holdings A 20 (20 x 250 = 5000) and B 5 (5 x 400 = 2000), total 7000:
  w_A = 5000/7000 = 5/7 = 0.714286, w_B = 2/7 = 0.285714.
* 1-year window: requested 2023-05-23 .. 2024-05-23 = 253 sessions -> performance window
  (2023-05-23, 2024-05-23, 253); 252 returns -> risk window (2023-05-24, 2024-05-23, 252).
  Return k = 98..349: 126 odd ("+") and 126 even ("-"), the first one "-".
* Portfolio daily return r = +/-a with a = (5/7)(0.01) + (2/7)(0.005) = 0.06/7 = 0.008571429.
  With 126 "+" and 126 "-", mean 0, so sample var = n a^2 / (n - 1) with n = 252, and
  vol = a sqrt(252 x 252 / 251) = 0.008571429 x 15.906099 = 0.136338.
* Hashes are SHA-256 of a short ASCII text; to check one in PowerShell:
    $t = '{"v":1,"holdings":[["AAA.DEMO","20/1"],["BBB.DEMO","5/1"]]}'
    [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash(
        [Text.Encoding]::UTF8.GetBytes($t))).Replace("-","").ToLower()
* Hand examples use abs=1e-6; identities rel=1e-9 / abs=1e-12 (PLAN section 6, rule 8).
  Hashes, ids, dates, counts and exact Fractions are compared exactly.
"""

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from copilot.domain import Holding, Trade
from copilot.engine.alignment import (
    DROPPED_OBSERVATIONS,
    PERFORMANCE_SUBWINDOW,
    PERFORMANCE_UNAVAILABLE,
    VALUATION_SESSION_FALLBACK,
    WINDOW_SHORTENED,
    DataUnavailable,
    PerformanceWindow,
    RiskWindow,
)
from copilot.engine.analysis import (
    run_analysis,
    run_comparison,
    run_reallocation,
    run_valuation,
)
from copilot.engine.context import (
    MAX_HASHABLE_SHARES_EXPONENT,
    DataVersion,
    base_portfolio_hash,
)
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import PriceSeries
from copilot.market_data.service import STALE_CACHE, DataWarning, VersionedSeries

T = consecutive_sessions(date(2023, 1, 3), date(2024, 5, 23))
K = {d: k for k, d in enumerate(T)}
A, B, C, X, Y = "AAA.DEMO", "BBB.DEMO", "CCC.DEMO", "IDX.DEMO", "IDY.DEMO"
CLOSE = {A: 250.0, B: 400.0, C: 560.0, X: 500.0, Y: 500.0}
AMP = {A: 0.01, B: 0.005, C: 0.02, X: 0.01, Y: 0.01}
SOURCE = "synthetic-test"
FETCHED = datetime(2024, 5, 23, 20, 30, tzinfo=UTC)
NOW = datetime(2024, 5, 23, 21, 0, tzinfo=UTC)
HAND = {"abs": 1e-6}
IDENTITY = {"rel": 1e-9, "abs": 1e-12}

VALUED = "Holdings are valued at the raw close on {}."
CONSTANT = "Hypothetical: today's weights, held constant and rebalanced daily."
NO_COSTS = "No fees, taxes or slippage are included."
LEGS = "Both legs of every trade are valued at the raw close on {}."

# Pinned digests (payload text -> SHA-256); see Q2 and the PowerShell check above.
HASH_A20_B5 = "de044a0d4ec65464578417c2fa39dfc42ac5a6e06dbda81ee1964ecab616be48"
HASH_A21_B5 = "ec01f6713711f5679e4c49f5b1a15774c2a452658a30c1d8dc6e44bd5d0f3361"
HASH_A20000001E6_B5 = "f137359a633f311c32f9a8e108cc737c757c270749358511a2c31ec60ed7d672"
HASH_A1_5 = "8b8c61be48229cc94e64d87083cdcd2853dfba2b6f38bfe1e6a9f42dcc02cc8f"
HASH_EMPTY = "0ef7caa0fccd55343997ae39953c434872b116ea63e35b3b82939f48ccaf505f"
HASH_A10_B5_C125_28 = "7d9ce8f7283f4f3d2105754415d0f0053b15d6c82bd57065d7532984d26ca908"
HASH_A15_B5_C125_56 = "8c8d4547472dea3612581c68117aa6e3d09710d2214f0e8394a33535b063c7ea"


def make_series(
    ticker: str, last: date = date(2024, 5, 23), missing: tuple[date, ...] = ()
) -> PriceSeries:
    """Bars on T[0]..`last` except `missing`; raw close constant, adjusted close alternating."""
    adj, dates, closes, adjs = 100.0, [], [], []
    for k, day in enumerate(T):
        if day > last:
            break
        if k > 0:
            adj *= 1 + AMP[ticker] if k % 2 == 1 else 1 - AMP[ticker]
        if day in missing:
            continue
        dates.append(day)
        closes.append(CLOSE[ticker])
        adjs.append(adj)
    frame = pd.DataFrame({"close": closes, "adj_close": adjs}, index=pd.DatetimeIndex(dates))
    return PriceSeries(ticker, SOURCE, frame)


def versioned(
    ticker: str,
    fetch_id: str | None = None,
    last: date = date(2024, 5, 23),
    missing: tuple[date, ...] = (),
    warnings: tuple[DataWarning, ...] = (),
    fetched_at: datetime = FETCHED,
) -> VersionedSeries:
    return VersionedSeries(
        make_series(ticker, last, missing), fetch_id or f"fetch-{ticker}", fetched_at, warnings
    )


def market(*tickers: str, **overrides: VersionedSeries) -> dict[str, VersionedSeries]:
    """market(A, B, X) -> standard versioned series; market(A, B, X=versioned(X, ...)) overrides."""
    names = {"A": A, "B": B, "C": C, "X": X, "Y": Y}
    data = {t: versioned(t) for t in tickers}
    data.update({names[k]: v for k, v in overrides.items()})
    return data


def hold(**shares: str) -> list[Holding]:
    """hold(A="20", B="5") -> [Holding(AAA.DEMO, 20), Holding(BBB.DEMO, 5)], in that order."""
    names = {"A": A, "B": B, "C": C}
    return [Holding(ticker=names[k], shares=v) for k, v in shares.items()]


def half_a_to_c() -> list[Trade]:
    return [Trade(sell_ticker=A, buy_ticker=C, fraction="0.5")]


def analysis(holdings=None, series=None, benchmark=X, lookback_years=1, now=NOW):
    holdings = hold(A="20", B="5") if holdings is None else holdings
    series = market(A, B, X) if series is None else series
    return run_analysis(
        holdings, series, benchmark=benchmark, lookback_years=lookback_years, now=now
    )


def comparison(holdings=None, series=None, benchmark=X, lookback_years=1, now=NOW):
    holdings = hold(A="20", B="5") if holdings is None else holdings
    series = market(A, B, X) if series is None else series
    return run_comparison(
        holdings, series, benchmark=benchmark, lookback_years=lookback_years, now=now
    )


def valuation_run(holdings=None, series=None, benchmark=X, now=NOW):
    holdings = hold(A="20", B="5") if holdings is None else holdings
    series = market(A, B, X) if series is None else series
    return run_valuation(holdings, series, benchmark=benchmark, now=now)


def reallocation(
    holdings=None, trades=None, series=None, benchmark=X, lookback_years=1, now=NOW, **kwargs
):
    holdings = hold(A="20", B="5") if holdings is None else holdings
    trades = half_a_to_c() if trades is None else trades
    series = market(A, B, C, X) if series is None else series
    return run_reallocation(
        holdings,
        trades,
        series,
        benchmark=benchmark,
        lookback_years=lookback_years,
        now=now,
        **kwargs,
    )


def codes(result) -> list[str]:
    return [w.code for w in result.warnings]


def oracle_hash(shares: dict[str, Fraction]) -> str:
    """Q2, written out independently: sorted [ticker, "p/q"] pairs in compact JSON, SHA-256."""
    pairs = [[t, f"{f.numerator}/{f.denominator}"] for t, f in sorted(shares.items())]
    text = json.dumps({"v": 1, "holdings": pairs}, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint() -> dict:
    """Every id of one reallocation run; used in-process and in child processes (I7)."""
    result = reallocation()
    return {
        "base": result.base_portfolio_hash,
        "scenarios": result.scenarios,
        "context_id": result.context.context_id,
    }


# --------------------------------------------------------------------------------------------
# H. base_portfolio_hash (Q2)
# --------------------------------------------------------------------------------------------


def test_h1_pinned_digest_for_a_known_portfolio():
    # payload {"v":1,"holdings":[["AAA.DEMO","20/1"],["BBB.DEMO","5/1"]]}
    assert base_portfolio_hash(hold(A="20", B="5")) == HASH_A20_B5


def test_h2_holding_order_does_not_count():
    assert base_portfolio_hash(hold(B="5", A="20")) == HASH_A20_B5


def test_h3_equivalent_share_text_gives_one_hash():
    # 1.5 = 1.50 = 1.500000 = 3/2; payload {"v":1,"holdings":[["AAA.DEMO","3/2"]]}
    for shares in ("1.5", "1.50", Decimal("1.500000"), " 1.5 "):
        assert base_portfolio_hash([Holding(ticker=A, shares=shares)]) == HASH_A1_5


def test_h4_ids_and_timestamps_do_not_count():
    saved = [
        Holding(
            id=7,
            portfolio_id=1,
            ticker=A,
            shares="20",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            updated_at=datetime(2024, 5, 1, tzinfo=UTC),
        ),
        Holding(id=9, portfolio_id=1, ticker=B, shares="5"),
    ]
    assert base_portfolio_hash(saved) == HASH_A20_B5


def test_h5_editing_saved_shares_changes_the_hash():
    # A 20 -> 21: payload ...["AAA.DEMO","21/1"]...
    assert base_portfolio_hash(hold(A="21", B="5")) == HASH_A21_B5
    # Smallest allowed edit, 20 -> 20.000001 = 20000001/1000000.
    assert base_portfolio_hash(hold(A="20.000001", B="5")) == HASH_A20000001E6_B5
    assert len({HASH_A20_B5, HASH_A21_B5, HASH_A20000001E6_B5}) == 3


def test_h6_adding_removing_or_renaming_a_holding_changes_the_hash():
    variants = [
        hold(A="20", B="5"),
        hold(A="20", B="5", C="1"),  # added
        hold(A="20"),  # removed
        hold(A="20", C="5"),  # B renamed to C, same shares
    ]
    hashes = [base_portfolio_hash(v) for v in variants]
    assert len(set(hashes)) == len(hashes)


def test_h7_empty_portfolio_has_a_hash():
    # payload {"v":1,"holdings":[]}
    assert base_portfolio_hash([]) == HASH_EMPTY


def test_h8_duplicate_tickers_are_refused():
    with pytest.raises(ValueError, match=A):
        base_portfolio_hash(hold(A="20") + hold(A="5"))


_POOL = [A, B, C, "DDD.DEMO", "EVCO.DEMO"]


@st.composite
def portfolios(draw):
    tickers = draw(st.lists(st.sampled_from(_POOL), min_size=1, max_size=5, unique=True))
    out = []
    for t in tickers:
        places = draw(st.integers(0, 6))
        units = draw(st.integers(1, 10**12))
        out.append(Holding(ticker=t, shares=Decimal(units).scaleb(-places)))
    return out


def with_trailing_zeros(shares: Decimal) -> str:
    """The same value as text with two extra zeros: 12 -> "12.00", 0.005 -> "0.00500"."""
    text = format(shares, "f")
    return text + ("00" if "." in text else ".00")


@settings(max_examples=200, deadline=None)
@given(portfolios(), st.randoms(use_true_random=False))
def test_h9_hash_matches_the_written_out_format_and_ignores_order(holdings, rng):
    expected = oracle_hash({h.ticker: Fraction(h.shares) for h in holdings})
    shuffled = list(holdings)
    rng.shuffle(shuffled)
    padded = [Holding(ticker=h.ticker, shares=with_trailing_zeros(h.shares)) for h in holdings]
    assert base_portfolio_hash(holdings) == expected
    assert base_portfolio_hash(shuffled) == expected
    assert base_portfolio_hash(padded) == expected
    edited = [holdings[0].model_copy(update={"shares": holdings[0].shares + Decimal("0.000001")})]
    assert base_portfolio_hash(edited + holdings[1:]) != expected


# --------------------------------------------------------------------------------------------
# S. Scenario ids and scenario hashes (Q3, Q4)
# --------------------------------------------------------------------------------------------


def test_s1_analysis_has_only_the_current_scenario_equal_to_the_base_hash():
    result = analysis()
    assert result.base_portfolio_hash == HASH_A20_B5
    assert result.scenarios == {"current": HASH_A20_B5}


def test_s2_reallocation_keeps_the_base_hash_and_hashes_the_after_holdings():
    # Sell 0.5 x 20 = 10 A at 250 = 2500 -> 2500 / 560 = 125/28 C.
    # After: A 10, B 5, C 125/28 -> payload [["AAA.DEMO","10/1"],["BBB.DEMO","5/1"],
    # ["CCC.DEMO","125/28"]].
    result = reallocation()
    assert result.base_portfolio_hash == HASH_A20_B5
    assert result.scenarios == {"current": HASH_A20_B5, "realloc:1": HASH_A10_B5_C125_28}


def test_s3_a_different_amount_gives_a_different_scenario_hash_and_the_same_base():
    # Sell 0.25 x 20 = 5 A = 1250 -> 1250 / 560 = 125/56 C. After: A 15, B 5, C 125/56.
    trades = [Trade(sell_ticker=A, buy_ticker=C, fraction="0.25")]
    result = reallocation(trades=trades)
    assert result.base_portfolio_hash == HASH_A20_B5
    assert result.scenarios == {"current": HASH_A20_B5, "realloc:1": HASH_A15_B5_C125_56}
    assert HASH_A15_B5_C125_56 != HASH_A10_B5_C125_28


def test_s4_scenario_number_names_the_id_but_not_the_hash():
    result = reallocation(scenario_number=2)
    assert result.scenarios == {"current": HASH_A20_B5, "realloc:2": HASH_A10_B5_C125_28}


def test_s5_a_round_trip_back_to_the_saved_holdings_has_the_base_hash():
    # Sell 10 A (2500) -> 125/28 C; sell all C (125/28 x 560 = 2500) -> 2500 / 250 = 10 A.
    # After: A 20, B 5 (C sold out) -> the saved holdings exactly.
    trades = [
        Trade(sell_ticker=A, buy_ticker=C, shares="10"),
        Trade(sell_ticker=C, buy_ticker=A, fraction="1"),
    ]
    result = reallocation(trades=trades)
    assert result.scenarios == {"current": HASH_A20_B5, "realloc:1": HASH_A20_B5}


@pytest.mark.parametrize("number", [0, -1, True, 1.0, "1"])
def test_s6_bad_scenario_number_is_refused(number):
    with pytest.raises(ValueError, match="scenario_number"):
        reallocation(scenario_number=number)


def test_s7_valuation_and_comparison_have_only_the_current_scenario():
    assert valuation_run().scenarios == {"current": HASH_A20_B5}
    assert comparison().scenarios == {"current": HASH_A20_B5}
    assert valuation_run().base_portfolio_hash == HASH_A20_B5
    assert comparison().base_portfolio_hash == HASH_A20_B5


# --------------------------------------------------------------------------------------------
# C. AnalysisContext contents (Q5-Q11)
# --------------------------------------------------------------------------------------------


def dv(*tickers: str) -> tuple[DataVersion, ...]:
    return tuple(DataVersion(t, f"fetch-{t}", SOURCE, FETCHED) for t in sorted(tickers))


def test_c1_analysis_context_one_year():
    ctx = analysis().context
    assert ctx.valuation_session == date(2024, 5, 23)
    assert ctx.performance_window == PerformanceWindow(date(2023, 5, 23), date(2024, 5, 23), 253)
    assert ctx.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 252)
    assert ctx.benchmark == X
    assert ctx.data_version == dv(A, B, X)
    assert ctx.assumptions == (VALUED.format("2024-05-23"), CONSTANT, NO_COSTS)


def test_c2_unrelated_series_are_not_in_the_data_version():
    ctx = analysis(series=market(A, B, C, X, Y)).context
    assert ctx.data_version == dv(A, B, X)


def test_c3_valuation_context_has_no_windows():
    ctx = valuation_run().context
    assert ctx.valuation_session == date(2024, 5, 23)
    assert ctx.performance_window is None
    assert ctx.risk_window is None
    assert ctx.benchmark == X
    assert ctx.data_version == dv(A, B, X)
    assert ctx.assumptions == (VALUED.format("2024-05-23"),)


def test_c4_reallocation_context_includes_the_buy_ticker():
    result = reallocation()
    ctx = result.context
    assert ctx.valuation_session == date(2024, 5, 23)
    assert ctx.performance_window == PerformanceWindow(date(2023, 5, 23), date(2024, 5, 23), 253)
    assert ctx.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 252)
    assert ctx.data_version == dv(A, B, C, X)
    assert ctx.assumptions == (
        VALUED.format("2024-05-23"),
        CONSTANT,
        NO_COSTS,
        LEGS.format("2024-05-23"),
    )
    # The result's own windows are the context's.
    assert result.result.risk_window == ctx.risk_window
    assert result.result.performance_window == ctx.performance_window


def test_c5_analysis_and_comparison_share_one_context():
    assert analysis().context == comparison().context
    assert analysis().context.context_id == comparison().context.context_id


def test_c6_benchmark_without_the_latest_bar_moves_every_date_back_one_session():
    # X has no bar on 2024-05-23 -> valuation session 2024-05-22 (age 1, warned).
    # 1y: 2023-05-22 .. 2024-05-22 = 253 sessions, 252 returns from 2023-05-23.
    series = market(A, B, X=versioned(X, missing=(date(2024, 5, 23),)))
    result = analysis(series=series)
    ctx = result.context
    assert ctx.valuation_session == date(2024, 5, 22)
    assert ctx.performance_window == PerformanceWindow(date(2023, 5, 22), date(2024, 5, 22), 253)
    assert ctx.risk_window == RiskWindow(date(2023, 5, 23), date(2024, 5, 22), 252)
    assert ctx.assumptions[0] == VALUED.format("2024-05-22")
    assert VALUATION_SESSION_FALLBACK in codes(result)
    assert result.result.valuation.session == date(2024, 5, 22)


def test_c7_benchmark_gap_shortens_the_analysis_windows():  # depends on Q5 option (a)
    # X has no bar on 2024-01-02: returns dated 2024-01-02 and 2024-01-03 are lost (252 - 2 = 250);
    # the latest continuous run is 2024-01-03 .. 2024-05-23 = 99 sessions.
    series = market(A, B, X=versioned(X, missing=(date(2024, 1, 2),)))
    result = analysis(series=series)
    assert result.context.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 250)
    assert result.context.performance_window == PerformanceWindow(
        date(2024, 1, 3), date(2024, 5, 23), 99
    )
    assert DROPPED_OBSERVATIONS in codes(result)
    assert PERFORMANCE_SUBWINDOW in codes(result)
    assert X in next(w.message for w in result.warnings if w.code == PERFORMANCE_SUBWINDOW)


def test_c8_benchmark_gap_shortens_both_sides_of_a_reallocation():  # depends on Q5 option (a)
    series = market(A, B, C, X=versioned(X, missing=(date(2024, 1, 2),)))
    result = reallocation(series=series)
    assert result.context.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 250)
    assert result.context.performance_window == PerformanceWindow(
        date(2024, 1, 3), date(2024, 5, 23), 99
    )
    assert result.result.risk_window == result.context.risk_window
    assert result.result.performance_window == result.context.performance_window


def test_c9_three_year_lookback_with_shorter_history_is_shortened_and_warned():
    # Requested 2021-05-23 .. 2024-05-23, but every series starts 2023-01-03:
    # 350 sessions 2023-01-03 .. 2024-05-23, 349 returns from 2023-01-04.
    result = analysis(lookback_years=3)
    assert result.context.performance_window == PerformanceWindow(
        date(2023, 1, 3), date(2024, 5, 23), 350
    )
    assert result.context.risk_window == RiskWindow(date(2023, 1, 4), date(2024, 5, 23), 349)
    assert WINDOW_SHORTENED in codes(result)


def test_c10_leap_day_session_starts_on_feb_28():
    # NOW 2024-02-29 22:00 UTC (close 16:00 EST = 21:00 UTC) -> session 2024-02-29.
    # 1y before Feb 29 -> Feb 28: 2023-02-28 .. 2024-02-29 = 253 sessions, returns from 2023-03-01.
    end = date(2024, 2, 29)
    fetched = datetime(2024, 2, 29, 21, 30, tzinfo=UTC)
    series = {t: versioned(t, last=end, fetched_at=fetched) for t in (A, B, X)}
    ctx = analysis(series=series, now=datetime(2024, 2, 29, 22, 0, tzinfo=UTC)).context
    assert ctx.valuation_session == end
    assert ctx.performance_window == PerformanceWindow(date(2023, 2, 28), end, 253)
    assert ctx.risk_window == RiskWindow(date(2023, 3, 1), end, 252)


def test_c11_before_the_close_the_previous_session_is_used_without_a_warning():
    # 19:00 UTC on 2024-05-23 is before the 20:00 UTC close: latest completed is 2024-05-22,
    # age 0, so no fallback warning. 1y: 2023-05-22 .. 2024-05-22.
    series = {t: versioned(t, last=date(2024, 5, 22)) for t in (A, B, X)}
    result = analysis(series=series, now=datetime(2024, 5, 23, 19, 0, tzinfo=UTC))
    assert result.context.valuation_session == date(2024, 5, 22)
    assert result.context.performance_window == PerformanceWindow(
        date(2023, 5, 22), date(2024, 5, 22), 253
    )
    assert VALUATION_SESSION_FALLBACK not in codes(result)


STALE_B = DataWarning(
    STALE_CACHE,
    B,
    "Could not refresh BBB.DEMO (outage); showing the last complete fetch from "
    "2024-05-22T21:00:00+00:00.",
)
STALE_C = DataWarning(STALE_CACHE, C, "Could not refresh CCC.DEMO (outage); unrelated.")


def test_c12_data_warnings_of_involved_series_are_returned():
    series = market(A, X, B=versioned(B, warnings=(STALE_B,)), C=versioned(C, warnings=(STALE_C,)))
    result = analysis(series=series)  # C is not involved
    stale = [w for w in result.warnings if w.code == STALE_CACHE]
    assert [w.message for w in stale] == [STALE_B.message]


def test_c13_result_warning_order():  # depends on Q5 option (a)
    # B stale; X lacks 2024-05-23 (fallback to 2024-05-22) and 2024-01-02 (gap in the window).
    series = market(
        A,
        B=versioned(B, warnings=(STALE_B,)),
        X=versioned(X, missing=(date(2024, 1, 2), date(2024, 5, 23))),
    )
    result = analysis(series=series)
    assert codes(result) == [
        STALE_CACHE,
        VALUATION_SESSION_FALLBACK,
        DROPPED_OBSERVATIONS,
        PERFORMANCE_SUBWINDOW,
    ]


def test_c14_unavailable_performance_has_no_performance_window():
    # A lacks 2024-05-01: the run 2024-05-02 .. 2024-05-23 has 16 sessions (< 60).
    # Risk keeps 252 - 2 = 250 returns.
    series = market(B, X, A=versioned(A, missing=(date(2024, 5, 1),)))
    result = analysis(series=series)
    assert result.context.performance_window is None
    assert result.result.performance is None
    assert result.context.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 250)
    assert PERFORMANCE_UNAVAILABLE in codes(result)


# --------------------------------------------------------------------------------------------
# I. Identical inputs give identical ids; each id changes only with what it covers (Q2, Q7, Q8)
# --------------------------------------------------------------------------------------------


def ids(result):
    return result.base_portfolio_hash, result.scenarios, result.context.context_id


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_i1_identical_inputs_give_identical_ids(run):
    first, second = run(), run()  # every input object is rebuilt
    assert ids(first) == ids(second)
    assert first.context == second.context


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_i2_a_later_clock_in_the_same_session_changes_nothing(run):
    later = datetime(2024, 5, 23, 23, 30, tzinfo=UTC)
    assert ids(run(now=later)) == ids(run())


def test_i3_a_new_fetch_changes_the_context_but_not_the_hashes():
    refetched = analysis(series=market(A, B, X=versioned(X, fetch_id="fetch-IDX.DEMO-2")))
    base = analysis()
    assert refetched.context.context_id != base.context.context_id
    assert refetched.base_portfolio_hash == base.base_portfolio_hash
    assert refetched.scenarios == base.scenarios


def test_i4_a_different_lookback_changes_the_context():
    assert analysis(lookback_years=3).context.context_id != analysis().context.context_id


def test_i5_a_different_benchmark_changes_the_context():
    # Y has exactly X's prices; only the name and data version differ.
    other = analysis(series=market(A, B, Y), benchmark=Y)
    assert other.context.benchmark == Y
    assert other.context.context_id != analysis().context.context_id


def test_i6_shares_change_the_base_hash_but_not_the_context():
    edited = analysis(holdings=hold(A="40", B="5"))
    assert edited.base_portfolio_hash != HASH_A20_B5
    assert edited.context.context_id == analysis().context.context_id


def test_i7_ids_do_not_depend_on_the_process():
    # Guards against Python's per-process string hashing (hash(), set order) leaking into ids.
    script = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('context_tests', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "print(json.dumps(mod.fingerprint()))\n"
    )
    here = fingerprint()
    for seed in ("0", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        try:
            done = subprocess.run(
                [sys.executable, "-c", script, __file__],
                capture_output=True,
                text=True,
                env=env,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            pytest.fail("child process did not finish within 180s")
        assert done.returncode == 0, done.stderr[-2000:]
        assert json.loads(done.stdout.splitlines()[-1]) == here


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_i8_ids_are_sha256_hex(run):
    result = run()
    for value in (
        result.base_portfolio_hash,
        result.context.context_id,
        *result.scenarios.values(),
    ):
        assert len(value) == 64 and set(value) <= set("0123456789abcdef")


# --------------------------------------------------------------------------------------------
# R. Results: the approved functions' outputs, on the context's dates (hand values)
# --------------------------------------------------------------------------------------------


def test_r1_analysis_results():
    out = analysis().result
    a = 0.06 / 7
    # Weights 5/7 and 2/7 at the raw close on 2024-05-23; total 7000.
    assert out.valuation.session == date(2024, 5, 23)
    assert out.valuation.total_value == pytest.approx(7000.0, **HAND)
    assert [p.weight for p in out.valuation.positions] == pytest.approx([5 / 7, 2 / 7], **HAND)
    # vol = a sqrt(252 x 252 / 251) = 0.136338 (holdings only; the benchmark is not a position).
    assert out.risk.volatility == pytest.approx(0.136338, **HAND)
    assert set(out.risk.risk_contributions) == {A, B}
    # 126 "+" and 126 "-": V_T = (1 - a^2)^126, total = -0.009215;
    # annualized = V_T^(365.25 / 366) - 1 = -0.009196 (2023-05-23 -> 2024-05-23 is 366 days);
    # peak V_0 = 1, trough V_251 = (1 - a)(1 - a^2)^125 -> max drawdown -0.017635.
    assert out.performance.total_return == pytest.approx((1 - a * a) ** 126 - 1, **HAND)
    assert out.performance.total_return == pytest.approx(-0.009215, **HAND)
    assert out.performance.annualized_return == pytest.approx(-0.009196, **HAND)
    assert out.performance.max_drawdown == pytest.approx(-0.017635, **HAND)
    # HHI = (5/7)^2 + (2/7)^2 = 29/49 = 0.591837; effective positions 49/29 = 1.689655.
    assert out.concentration.hhi == pytest.approx(29 / 49, **HAND)
    assert out.concentration.effective_positions == pytest.approx(1.689655, **HAND)
    # Coverage lists holdings then the benchmark (Q11).
    assert [c.ticker for c in out.coverage] == [A, B, X]


def test_r2_comparison_results():
    out = comparison().result
    # r_p = +/-0.06/7 and r_b = +/-0.01 in step: beta = (0.06/7) / 0.01 = 6/7, correlation 1.
    assert out.benchmark == X
    assert out.beta == pytest.approx(6 / 7, **HAND)
    assert out.correlation == pytest.approx(1.0, **HAND)
    assert out.portfolio_volatility == pytest.approx(0.136338, **HAND)
    # 0.01 x sqrt(252 x 252 / 251) = 0.159061.
    assert out.benchmark_volatility == pytest.approx(0.159061, **HAND)


def test_r3_reallocation_results_and_saved_holdings_untouched():
    holdings = hold(A="20", B="5")
    snapshot = [h.model_dump() for h in holdings]
    out = reallocation(holdings=holdings).result
    assert [h.model_dump() for h in holdings] == snapshot
    after = {p.ticker: p for p in out.after.positions}
    assert [p.ticker for p in out.after.positions] == [A, B, C]
    assert after[A].shares == Fraction(10)
    assert after[B].shares == Fraction(5)
    assert after[C].shares == Fraction(125, 28)
    # Values 2500, 2000, 2500 of 7000 -> 5/14, 2/7, 5/14.
    assert [p.weight for p in out.after.positions] == pytest.approx([5 / 14, 2 / 7, 5 / 14], **HAND)
    assert out.session == date(2024, 5, 23)


def test_r4_valuation_results():
    out = valuation_run().result
    assert out.session == date(2024, 5, 23)
    # Raw closes 250 and 400 (the adjusted closes are near 100, so a mix-up is visible).
    assert [p.ticker for p in out.positions] == [A, B]
    assert [p.price for p in out.positions] == pytest.approx([250.0, 400.0], **HAND)
    assert [p.value for p in out.positions] == pytest.approx([5000.0, 2000.0], **HAND)


# --------------------------------------------------------------------------------------------
# E. Errors (Q6, Q7, Q12)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_e1_missing_series_for_a_holding(run):
    series = market(B, C, X)
    with pytest.raises(DataUnavailable, match=A):
        run(series=series)


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_e2_missing_series_for_the_benchmark(run):
    series = market(A, B, C)
    with pytest.raises(DataUnavailable, match=X):
        run(series=series)


def test_e3_missing_series_for_a_buy_ticker():
    with pytest.raises(DataUnavailable, match=C):
        reallocation(series=market(A, B, X))


@pytest.mark.parametrize("run", [analysis, comparison, reallocation])
@pytest.mark.parametrize("lookback", [0, 2, 10, True, 1.0, "1y"])
def test_e4_bad_lookback_is_refused(run, lookback):
    with pytest.raises(ValueError, match="lookback"):
        run(lookback_years=lookback)


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_e5_naive_clock_is_refused(run):
    with pytest.raises(ValueError):
        run(now=datetime(2024, 5, 23, 21, 0))


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_e6_no_holdings_is_refused(run):
    with pytest.raises(ValueError):
        run(holdings=[])


def test_e7_series_filed_under_the_wrong_ticker_is_refused():
    series = market(B, X)
    series[A] = versioned(C)  # key AAA.DEMO, series CCC.DEMO
    with pytest.raises(ValueError, match=A):
        analysis(series=series)


def test_e8_a_valuation_session_six_sessions_old_is_unavailable():
    # Every series ends 2024-05-15; 2024-05-15 .. 2024-05-23 is 7 sessions, so age 6 > 5.
    series = {t: versioned(t, last=date(2024, 5, 15)) for t in (A, B, X)}
    with pytest.raises(DataUnavailable):
        analysis(series=series)


# --------------------------------------------------------------------------------------------
# P. Canonical context text and pinned context digests (Q8 serialization; revision 2)
# --------------------------------------------------------------------------------------------
# Each literal is the exact canonical text for the standard inputs (holdings A 20, B 5; NOW;
# 1y; benchmark X; every series fetched 2024-05-23 20:30 UTC). Each digest is SHA-256 of that
# text and can be checked with the PowerShell one-liner in the module docstring.

_FETCHED_TEXT = "2024-05-23T20:30:00.000000+00:00"
_DV_ABX = (
    '[["AAA.DEMO","fetch-AAA.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"],'
    '["BBB.DEMO","fetch-BBB.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"],'
    '["IDX.DEMO","fetch-IDX.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"]]'
)
_DV_ABCX = (
    '[["AAA.DEMO","fetch-AAA.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"],'
    '["BBB.DEMO","fetch-BBB.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"],'
    '["CCC.DEMO","fetch-CCC.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"],'
    '["IDX.DEMO","fetch-IDX.DEMO","synthetic-test","2024-05-23T20:30:00.000000+00:00"]]'
)
CTX_TEXT_ANALYSIS = (
    '{"v":1,"data_version":' + _DV_ABX + ',"valuation_session":"2024-05-23",'
    '"performance_window":["2023-05-23","2024-05-23",253],'
    '"risk_window":["2023-05-24","2024-05-23",252],"benchmark":"IDX.DEMO",'
    '"assumptions":["Holdings are valued at the raw close on 2024-05-23.",'
    '"Hypothetical: today\'s weights, held constant and rebalanced daily.",'
    '"No fees, taxes or slippage are included."]}'
)
CTX_TEXT_VALUATION = (
    '{"v":1,"data_version":' + _DV_ABX + ',"valuation_session":"2024-05-23",'
    '"performance_window":null,"risk_window":null,"benchmark":"IDX.DEMO",'
    '"assumptions":["Holdings are valued at the raw close on 2024-05-23."]}'
)
CTX_TEXT_REALLOCATION = (
    '{"v":1,"data_version":' + _DV_ABCX + ',"valuation_session":"2024-05-23",'
    '"performance_window":["2023-05-23","2024-05-23",253],'
    '"risk_window":["2023-05-24","2024-05-23",252],"benchmark":"IDX.DEMO",'
    '"assumptions":["Holdings are valued at the raw close on 2024-05-23.",'
    '"Hypothetical: today\'s weights, held constant and rebalanced daily.",'
    '"No fees, taxes or slippage are included.",'
    '"Both legs of every trade are valued at the raw close on 2024-05-23."]}'
)
CTX_ANALYSIS = "5f71e686023f361e4d3270d06de71517d6054796aebbe0282806e1f2a1c17e7f"
CTX_VALUATION = "0812886cea50d4692ba583d982ee28eae4ee5112b4ad0d14f2648f87880e9e40"
CTX_REALLOCATION = "6e2f67f1e1bf48cf72af958724b3e9db64af6dfd0b48f257cb92b53b265b6c8f"


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def oracle_context_text(ctx) -> str:
    """Q8's canonical text, written out independently from an AnalysisContext's fields."""

    def window(w):
        return None if w is None else [w.start.isoformat(), w.end.isoformat(), w.observations]

    perf = ctx.performance_window
    payload = {
        "v": 1,
        "data_version": [
            [
                d.ticker,
                d.fetch_id,
                d.source,
                d.fetched_at.astimezone(UTC).isoformat(timespec="microseconds"),
            ]
            for d in ctx.data_version
        ],
        "valuation_session": ctx.valuation_session.isoformat(),
        "performance_window": None
        if perf is None
        else [perf.start.isoformat(), perf.end.isoformat(), perf.sessions],
        "risk_window": window(ctx.risk_window),
        "benchmark": ctx.benchmark,
        "assumptions": list(ctx.assumptions),
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def test_p1_pinned_analysis_context_text_and_digest():
    assert sha256_hex(CTX_TEXT_ANALYSIS) == CTX_ANALYSIS  # the literal and digest agree
    ctx = analysis().context
    assert oracle_context_text(ctx) == CTX_TEXT_ANALYSIS
    assert ctx.context_id == CTX_ANALYSIS
    assert comparison().context.context_id == CTX_ANALYSIS  # C5, now pinned


def test_p2_pinned_valuation_context_serializes_missing_windows_as_null():
    assert sha256_hex(CTX_TEXT_VALUATION) == CTX_VALUATION
    ctx = valuation_run().context
    assert oracle_context_text(ctx) == CTX_TEXT_VALUATION
    assert ctx.context_id == CTX_VALUATION


def test_p3_pinned_reallocation_context_text_and_digest():
    assert sha256_hex(CTX_TEXT_REALLOCATION) == CTX_REALLOCATION
    ctx = reallocation().context
    assert oracle_context_text(ctx) == CTX_TEXT_REALLOCATION
    assert ctx.context_id == CTX_REALLOCATION


def test_p4_non_ascii_text_is_escaped_in_the_canonical_text():
    # source "synthétique" serializes as "synthétique" (ensure_ascii=True).
    def accented(t):
        v = versioned(t)
        series = PriceSeries(t, "synthétique", v.series.to_frame())
        return VersionedSeries(series, v.fetch_id, v.fetched_at, v.warnings)

    ctx = analysis(series={t: accented(t) for t in (A, B, X)}).context
    text = oracle_context_text(ctx)
    assert '"synth\\u00e9tique"' in text
    assert text.isascii()
    assert ctx.context_id == sha256_hex(text)
    assert ctx.context_id != CTX_ANALYSIS


def test_p5_unavailable_performance_serializes_as_null_with_the_risk_window_kept():
    # C14's inputs: performance_window null, risk window ["2023-05-24","2024-05-23",250].
    ctx = analysis(series=market(B, X, A=versioned(A, missing=(date(2024, 5, 1),)))).context
    text = oracle_context_text(ctx)
    assert '"performance_window":null,"risk_window":["2023-05-24","2024-05-23",250]' in text
    assert ctx.context_id == sha256_hex(text)


# --------------------------------------------------------------------------------------------
# Z. Equivalent timezones (Q7, Q8 serialization; revision 2)
# --------------------------------------------------------------------------------------------
EDT = timezone(timedelta(hours=-4))  # New York in May
CEST = timezone(timedelta(hours=2))
IST = timezone(timedelta(hours=5, minutes=30))
JST = timezone(timedelta(hours=9))


def test_z1_fetched_at_in_another_timezone_gives_the_same_context():
    # 22:30+02:00 is 20:30 UTC: same instant, same canonical text.
    same = datetime(2024, 5, 23, 22, 30, tzinfo=CEST)
    ctx = analysis(series={t: versioned(t, fetched_at=same) for t in (A, B, X)}).context
    assert ctx.context_id == CTX_ANALYSIS
    assert ctx.data_version == dv(A, B, X)
    assert all(d.fetched_at.utcoffset() == timedelta(0) for d in ctx.data_version)


def test_z2_mixed_fetched_at_timezones_give_the_same_context():
    # 16:30-04:00, 02:00+05:30 the next day, and 20:30 UTC are all 2024-05-23 20:30 UTC.
    series = market(
        X,
        A=versioned(A, fetched_at=datetime(2024, 5, 23, 16, 30, tzinfo=EDT)),
        B=versioned(B, fetched_at=datetime(2024, 5, 24, 2, 0, tzinfo=IST)),
    )
    assert analysis(series=series).context.context_id == CTX_ANALYSIS


@pytest.mark.parametrize("run", [valuation_run, analysis, comparison, reallocation])
def test_z3_now_in_another_timezone_gives_identical_ids(run):
    # 17:00-04:00 is 21:00 UTC.
    assert ids(run(now=datetime(2024, 5, 23, 17, 0, tzinfo=EDT))) == ids(run())


def test_z4_now_whose_local_date_is_the_next_day_uses_the_utc_instant():
    # 2024-05-24 06:00+09:00 is 2024-05-23 21:00 UTC: the session is 2024-05-23, not 05-24.
    result = analysis(now=datetime(2024, 5, 24, 6, 0, tzinfo=JST))
    assert result.context.valuation_session == date(2024, 5, 23)
    assert result.context.context_id == CTX_ANALYSIS


def test_z5_naive_fetched_at_is_refused():
    series = market(A, X, B=versioned(B, fetched_at=datetime(2024, 5, 23, 20, 30)))
    with pytest.raises(ValueError, match="fetched_at"):
        analysis(series=series)


def test_z6_a_different_instant_changes_the_context():
    # One microsecond later serializes as "2024-05-23T20:30:00.000001+00:00".
    later = FETCHED + timedelta(microseconds=1)
    ctx = analysis(series=market(A, B, X=versioned(X, fetched_at=later))).context
    assert '"2024-05-23T20:30:00.000001+00:00"' in oracle_context_text(ctx)
    assert ctx.context_id != CTX_ANALYSIS


# --------------------------------------------------------------------------------------------
# G. Pre-conversion size guard (Q14; revision 2)
# --------------------------------------------------------------------------------------------
# Accepted: shares < 10**1000, i.e. Decimal.adjusted() <= 999. Refused: >= 10**1000.
NINES_1000 = "9" * 1000  # 10**1000 - 1, adjusted() = 999: the largest integer accepted
TEN_POW_1000 = "1" + "0" * 1000  # 10**1000, adjusted() = 1000: the smallest value refused
GUARD_MESSAGE = r"10\*\*1000"


def test_g0_the_guard_constant():
    assert MAX_HASHABLE_SHARES_EXPONENT == 1000


@pytest.mark.parametrize(
    "shares",
    [
        NINES_1000,  # 10**1000 - 1 -> "999...9/1" (1000 nines)
        NINES_1000 + ".999999",  # 10**1000 - 10**-6 -> (10**1006 - 1)/10**6, already reduced
        Decimal("9.999999E+999"),  # 9999999 x 10**993, adjusted() = 999
    ],
)
def test_g1_largest_accepted_share_counts_are_hashed(shares):
    holding = Holding(ticker=A, shares=shares)
    assert holding.shares.adjusted() == 999
    assert base_portfolio_hash([holding]) == oracle_hash({A: Fraction(holding.shares)})


def test_g2_the_largest_accepted_payload_spells_out_every_digit():
    # payload {"v":1,"holdings":[["AAA.DEMO","<1000 nines>/1"]]}
    text = '{"v":1,"holdings":[["AAA.DEMO","' + NINES_1000 + '/1"]]}'
    assert base_portfolio_hash([Holding(ticker=A, shares=NINES_1000)]) == sha256_hex(text)


@pytest.mark.parametrize(
    "shares",
    [
        TEN_POW_1000,  # 10**1000 as plain text
        Decimal("1E+1000"),
        Decimal("10E+999"),  # the same value with another exponent
        Decimal("1.000000E+1000"),
        TEN_POW_1000 + ".000001",
    ],
)
def test_g3_smallest_refused_share_counts(shares):
    holding = Holding(ticker=A, shares=shares)
    assert holding.shares.adjusted() == 1000
    with pytest.raises(ValueError, match=GUARD_MESSAGE):
        base_portfolio_hash([holding])


def test_g4_the_refusal_names_the_too_large_holding():
    holdings = [Holding(ticker=A, shares="20"), Holding(ticker=B, shares=TEN_POW_1000)]
    with pytest.raises(ValueError, match=B) as error:
        base_portfolio_hash(holdings)
    assert A not in str(error.value)


def test_g5_a_long_coefficient_with_a_small_value_is_accepted():
    # 1 followed by 20000 zeros at exponent -20000 is exactly 1: adjusted() = 0 -> "1/1".
    shares = Decimal((0, (1,) + (0,) * 20_000, -20_000))
    holding = Holding(ticker=A, shares=shares)
    assert base_portfolio_hash([holding]) == oracle_hash({A: Fraction(1)})


# G6: the direct timeout regression. Each case runs once in a CHILD process with a hard timeout,
# so a missing or late guard fails in bounded time instead of hanging the suite.
#   hash_absurd          base_portfolio_hash, Decimal("1E+999999999999999999")  -> ValueError
#   hash_absurd_second   the same in second place, after A 20                    -> ValueError
#   hash_long_coeff      G5's value (1 with 200000 zeros at exponent -200000)   -> hash of 1/1
#   valuation_absurd     run_valuation with the absurd holding                   -> ValueError
#   analysis_absurd      run_analysis with the absurd holding                    -> ValueError
#   comparison_absurd    run_comparison with the absurd holding (revision 4)     -> ValueError
#   reallocation_absurd  run_reallocation with the absurd holding                -> ValueError
SIZE_GUARD_TIMEOUT_SECONDS = 120
ABSURD = "1E+999999999999999999"


def _outcome(call) -> dict:
    try:
        return {"hash": call()}
    except Exception as error:  # noqa: BLE001 - the child reports any outcome
        return {"error": type(error).__name__, "message": str(error)[:300]}


def size_guard_outcomes() -> dict:
    """Run in the child process by G6."""
    absurd = Holding(ticker=A, shares=Decimal(ABSURD))
    long_one = Holding(ticker=A, shares=Decimal((0, (1,) + (0,) * 200_000, -200_000)))
    return {
        "hash_absurd": _outcome(lambda: base_portfolio_hash([absurd])),
        "hash_absurd_second": _outcome(
            lambda: base_portfolio_hash([Holding(ticker=B, shares="20"), absurd])
        ),
        "hash_long_coeff": _outcome(lambda: base_portfolio_hash([long_one])),
        "valuation_absurd": _outcome(lambda: valuation_run(holdings=[absurd]).context.context_id),
        "analysis_absurd": _outcome(lambda: analysis(holdings=[absurd]).context.context_id),
        "comparison_absurd": _outcome(lambda: comparison(holdings=[absurd]).context.context_id),
        "reallocation_absurd": _outcome(
            lambda: (
                reallocation(holdings=[absurd, Holding(ticker=B, shares="5")]).context.context_id
            )
        ),
    }


@pytest.fixture(scope="module")
def size_guard_results():
    script = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('context_tests', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "print(json.dumps(mod.size_guard_outcomes()))\n"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", script, __file__],
            capture_output=True,
            text=True,
            timeout=SIZE_GUARD_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"size-guard cases did not finish within {SIZE_GUARD_TIMEOUT_SECONDS}s")
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("case", ["hash_absurd", "hash_absurd_second"])
def test_g6_absurd_share_count_is_refused_in_bounded_time(size_guard_results, case):
    outcome = size_guard_results[case]
    assert outcome.get("error") == "ValueError", outcome
    assert A in outcome["message"] and "10**1000" in outcome["message"]


def test_g6_long_coefficient_is_hashed_in_bounded_time(size_guard_results):
    assert size_guard_results["hash_long_coeff"] == {"hash": oracle_hash({A: Fraction(1)})}


@pytest.mark.parametrize("case", ["valuation_absurd", "analysis_absurd", "reallocation_absurd"])
def test_g6_entry_points_refuse_an_absurd_holding_in_bounded_time(size_guard_results, case):
    outcome = size_guard_results[case]
    assert outcome.get("error") == "ValueError", outcome
    assert A in outcome["message"]


def test_g6_comparison_refuses_an_absurd_holding_in_bounded_time(size_guard_results):
    outcome = size_guard_results["comparison_absurd"]
    assert outcome.get("error") == "ValueError", outcome
    assert A in outcome["message"]


# --------------------------------------------------------------------------------------------
# M. Comparison integration: returned performance against the AnalysisContext (revision 4)
# --------------------------------------------------------------------------------------------
# R2 checks beta, correlation and volatilities only, and would accept both performance results
# being None. These cases pin the performance paths to the context's performance window.
#
# Closed forms (independent of the engine). Daily returns alternate, the first one "-":
#   portfolio a = 0.06/7 = 0.008571429; benchmark b = 0.01 (X moves in step with A and B).
#   With m "-"/"+" pairs:   V_T = (1 - x^2)^m          total = V_T - 1
#                           annualized = V_T^(365.25 / days) - 1
#                           trough = V just before the last "+" = (1 - x)(1 - x^2)^(m - 1)
#                           max drawdown = trough - 1   (peak is V_0 = 1, never exceeded)
# Complete data: window 2023-05-23 .. 2024-05-23, 253 sessions, 252 returns, m = 126, 366 days.
#   portfolio  total -0.009215  annualized -0.009196  max DD -0.017635
#   benchmark  total -0.012522  annualized -0.012496  max DD -0.022299
# Benchmark gap (X lacks 2024-01-02): window 2024-01-03 .. 2024-05-23, 99 sessions; the base is
#   k = 251, returns k = 252 .. 349 (98 = 49 pairs, first k = 252 even, "-"); days = 28 (Jan) +
#   29 + 31 + 30 + 23 = 141.
#   portfolio  total -0.003594  annualized -0.009283  max DD -0.012062
#   benchmark  total -0.004888  annualized -0.012613  max DD -0.014741
#   Risk window 250 returns (125 "+", 125 "-"): vol = x sqrt(252 x 250 / 249) = x x 15.906352
#   -> portfolio 0.136340, benchmark 0.159064; beta (0.06/7)/0.01 = 6/7, correlation 1.
# Unavailable performance (A lacks 2024-05-01): no performance window; the risk window loses
#   the returns dated 2024-05-01 (k = 333, "+") and 2024-05-02 (k = 334, "-"), so again 250
#   returns, 125 each: the same volatilities, beta and correlation as the gap case.
FULL_P = {"total": -0.009215, "annualized": -0.009196, "max_dd": -0.017635}
FULL_B = {"total": -0.012522, "annualized": -0.012496, "max_dd": -0.022299}
GAP_P = {"total": -0.003594, "annualized": -0.009283, "max_dd": -0.012062}
GAP_B = {"total": -0.004888, "annualized": -0.012613, "max_dd": -0.014741}


def closed_form(x: float, pairs: int, days: int) -> dict:
    total = (1 - x * x) ** pairs - 1
    return {
        "total": total,
        "annualized": (1 + total) ** (365.25 / days) - 1,
        "max_dd": (1 - x) * (1 - x * x) ** (pairs - 1) - 1,
    }


def figures(perf) -> dict:
    return {
        "total": perf.total_return,
        "annualized": perf.annualized_return,
        "max_dd": perf.max_drawdown,
    }


def assert_path_on_window(perf, window) -> None:
    """The growth path runs exactly over the context's performance window, V_0 = 1 on its base."""
    assert perf.growth.index[0].date() == window.start
    assert perf.growth.index[-1].date() == window.end
    assert len(perf.growth) == window.sessions
    assert perf.growth.iloc[0] == pytest.approx(1.0, **HAND)


def gap_series():
    return market(A, B, X=versioned(X, missing=(date(2024, 1, 2),)))


def unavailable_series():
    return market(B, X, A=versioned(A, missing=(date(2024, 5, 1),)))


def test_m1_complete_data_comparison_performance_matches_the_context():
    result = comparison()
    window = result.context.performance_window
    assert window == PerformanceWindow(date(2023, 5, 23), date(2024, 5, 23), 253)
    out = result.result
    assert out.portfolio_performance is not None
    assert out.benchmark_performance is not None
    assert_path_on_window(out.portfolio_performance, window)
    assert_path_on_window(out.benchmark_performance, window)
    a, b = 0.06 / 7, 0.01
    assert figures(out.portfolio_performance) == pytest.approx(closed_form(a, 126, 366), **HAND)
    assert figures(out.benchmark_performance) == pytest.approx(closed_form(b, 126, 366), **HAND)
    assert figures(out.portfolio_performance) == pytest.approx(FULL_P, **HAND)
    assert figures(out.benchmark_performance) == pytest.approx(FULL_B, **HAND)


def test_m2_benchmark_gap_comparison_uses_the_continuous_subwindow():
    result = comparison(series=gap_series())
    window = result.context.performance_window
    assert window == PerformanceWindow(date(2024, 1, 3), date(2024, 5, 23), 99)
    assert result.context.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 250)
    out = result.result
    assert out.portfolio_performance is not None
    assert out.benchmark_performance is not None
    assert_path_on_window(out.portfolio_performance, window)
    assert_path_on_window(out.benchmark_performance, window)
    a, b = 0.06 / 7, 0.01
    assert figures(out.portfolio_performance) == pytest.approx(closed_form(a, 49, 141), **HAND)
    assert figures(out.benchmark_performance) == pytest.approx(closed_form(b, 49, 141), **HAND)
    assert figures(out.portfolio_performance) == pytest.approx(GAP_P, **HAND)
    assert figures(out.benchmark_performance) == pytest.approx(GAP_B, **HAND)
    assert out.portfolio_volatility == pytest.approx(0.136340, **HAND)
    assert out.benchmark_volatility == pytest.approx(0.159064, **HAND)
    assert out.beta == pytest.approx(6 / 7, **HAND)
    assert out.correlation == pytest.approx(1.0, **HAND)
    assert DROPPED_OBSERVATIONS in codes(result)
    assert PERFORMANCE_SUBWINDOW in codes(result)


def test_m3_benchmark_gap_analysis_and_comparison_agree():
    analyzed, compared = analysis(series=gap_series()), comparison(series=gap_series())
    assert analyzed.context == compared.context
    assert analyzed.context.context_id == compared.context.context_id
    assert codes(analyzed) == codes(compared)
    portfolio = compared.result.portfolio_performance
    own = analyzed.result.performance
    assert list(own.growth.index) == list(portfolio.growth.index)
    assert own.growth.to_list() == pytest.approx(portfolio.growth.to_list(), **IDENTITY)
    assert figures(own) == pytest.approx(figures(portfolio), **IDENTITY)
    assert analyzed.result.risk.volatility == pytest.approx(
        compared.result.portfolio_volatility, **IDENTITY
    )


def test_m4_unavailable_performance_comparison_returns_no_paths():
    result = comparison(series=unavailable_series())
    assert result.context.performance_window is None
    assert result.context.risk_window == RiskWindow(date(2023, 5, 24), date(2024, 5, 23), 250)
    out = result.result
    assert out.portfolio_performance is None
    assert out.benchmark_performance is None
    # Risk-window figures are still reported.
    assert out.portfolio_volatility == pytest.approx(0.136340, **HAND)
    assert out.benchmark_volatility == pytest.approx(0.159064, **HAND)
    assert out.beta == pytest.approx(6 / 7, **HAND)
    assert out.correlation == pytest.approx(1.0, **HAND)
    assert PERFORMANCE_UNAVAILABLE in codes(result)
    assert analysis(series=unavailable_series()).context == result.context


@pytest.mark.parametrize(
    ("series", "expected"),
    [
        (None, {A: (252, 252, 0), B: (252, 252, 0), X: (252, 252, 0)}),
        (gap_series, {A: (252, 252, 0), B: (252, 252, 0), X: (252, 250, 2)}),
        (unavailable_series, {A: (252, 250, 2), B: (252, 252, 0), X: (252, 252, 0)}),
    ],
    ids=["complete", "benchmark_gap", "performance_unavailable"],
)
def test_m5_coverage_counts(series, expected):
    # 252 candidate returns after the 2023-05-23 base; one missing bar loses two returns.
    result = analysis(series=None if series is None else series())
    counts = {
        c.ticker: (c.candidate_returns, c.valid_returns, c.missing_returns)
        for c in result.result.coverage
    }
    assert counts == expected


# --------------------------------------------------------------------------------------------
# L. Long reallocation fraction: exact scenario hashing past the int-string limit (Q3, Q14;
#    revision 3)
# --------------------------------------------------------------------------------------------
# Holdings A 20, B 5; sell fraction f = 0.555...5 (5000 fives) of A for C; standard series.
# Let R = (10**5000 - 1) / 9, the repunit of 5000 ones. Then
#   f              = 5R / 10**5000
#   sold A         = 20 f = 100R / 10**5000 = R / 10**4998                  (about 11.11 shares)
#   A after        = 20 - R / 10**4998 = (2 x 10**4999 - R) / 10**4998     (about 8.89 shares)
#                    numerator 2000...0 - 111...1 = "8" x 4998 then "9" (4,999 digits)
#   proceeds       = 250 R / 10**4998
#   C bought       = proceeds / 560 = 250R / (560 x 10**4998) = R / (224 x 10**4996)  (about 4.96)
#                    because 250 / 560 = 25/56 and 56 x 10**4998 / 25 = 224 x 10**4996
#   B after        = 5/1
# All three are already in lowest terms: R and "8...89" end in 1 and 9 (odd, not divisible by 5),
# and R is not divisible by 7 (a repunit is divisible by 7 only when its length is a multiple of 6;
# 5000 = 6 x 833 + 2). So the canonical p/q texts are
#   A  "8" x 4998 + "9" + "/" + "1" + "0" x 4998
#   B  "5/1"
#   C  "1" x 5000 + "/" + "224" + "0" x 4996
# The numerators have 4,999 and 5,000 digits, past the default 4,300-digit int-to-str limit.
# Weights: A about 2222.22 / 7000 = 20/63 = 0.317460, B 2000 / 7000 = 2/7, C about
# 2777.78 / 7000 = 25/63 = 0.396825 (each within 1e-5000 of these, far inside abs=1e-6).
LONG_FRACTION = "0." + "5" * 5000
LONG_A_TEXT = "8" * 4998 + "9" + "/" + "1" + "0" * 4998
LONG_C_TEXT = "1" * 5000 + "/" + "224" + "0" * 4996
LONG_SCENARIO_TEXT = (
    '{"v":1,"holdings":[["AAA.DEMO","'
    + LONG_A_TEXT
    + '"],["BBB.DEMO","5/1"],["CCC.DEMO","'
    + LONG_C_TEXT
    + '"]]}'
)
HASH_LONG_SCENARIO = "a4e31dd8c09bf627f7d10a5d5a07830bda73a98424844a15628223f4af11d08b"
DEFAULT_INT_MAX_STR_DIGITS = 4300
LONG_FRACTION_TIMEOUT_SECONDS = 180


def long_fraction_outcome() -> dict:
    """Run in the child process by L1, at the default int-string limit.

    `sys.set_int_max_str_digits` is replaced for the duration, so any attempt to change the
    process-wide limit, even temporarily, is recorded and fails the run. Exact Fractions cannot be
    printed at this limit, so they are compared here and reported as booleans.
    """
    limit_before = sys.get_int_max_str_digits()
    attempts: list = []
    original = sys.set_int_max_str_digits

    def forbidden(maxdigits):
        attempts.append(maxdigits)
        raise AssertionError("sys.set_int_max_str_digits must not be called")

    sys.set_int_max_str_digits = forbidden
    try:
        trade = Trade(sell_ticker=A, buy_ticker=C, fraction=LONG_FRACTION)
        result = reallocation(trades=[trade])
        repunit = (10**5000 - 1) // 9
        after = {p.ticker: p.shares for p in result.result.after.positions}
        outcome = {
            "base": result.base_portfolio_hash,
            "scenarios": result.scenarios,
            "order": [p.ticker for p in result.result.after.positions],
            "sold_exact": result.result.trades[0].shares_sold == Fraction(repunit, 10**4998),
            "after_exact": after
            == {
                A: Fraction(2 * 10**4999 - repunit, 10**4998),
                B: Fraction(5),
                C: Fraction(repunit, 224 * 10**4996),
            },
            "weights": [p.weight for p in result.result.after.positions],
        }
    except Exception as error:  # noqa: BLE001 - the child reports any outcome
        outcome = {"error": type(error).__name__, "message": str(error)[:300]}
    finally:
        sys.set_int_max_str_digits = original
    outcome["limit_before"] = limit_before
    outcome["limit_after"] = sys.get_int_max_str_digits()
    outcome["set_attempts"] = attempts
    return outcome


@pytest.fixture(scope="module")
def long_fraction_result():
    script = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('context_tests', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "print(json.dumps(mod.long_fraction_outcome()))\n"
    )
    # The default limit is set explicitly, so a PYTHONINTMAXSTRDIGITS=0 environment cannot make
    # the regression pass without exercising the limit.
    env = {**os.environ, "PYTHONINTMAXSTRDIGITS": str(DEFAULT_INT_MAX_STR_DIGITS)}
    try:
        done = subprocess.run(
            [sys.executable, "-c", script, __file__],
            capture_output=True,
            text=True,
            env=env,
            timeout=LONG_FRACTION_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"long-fraction case did not finish within {LONG_FRACTION_TIMEOUT_SECONDS}s")
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


def test_l1_expected_text_and_digest_agree():
    # Built from string operations only; no int is printed.
    assert len(LONG_A_TEXT) == 4999 + 1 + 4999
    assert len(LONG_C_TEXT) == 5000 + 1 + 4999
    assert sha256_hex(LONG_SCENARIO_TEXT) == HASH_LONG_SCENARIO


def test_l1_runs_at_the_default_limit_without_changing_it(long_fraction_result):
    assert long_fraction_result["limit_before"] == DEFAULT_INT_MAX_STR_DIGITS
    assert long_fraction_result["limit_after"] == DEFAULT_INT_MAX_STR_DIGITS
    assert long_fraction_result["set_attempts"] == []


def test_l1_the_long_fraction_trade_is_accepted_and_applied_exactly(long_fraction_result):
    # No new trade limit and no rounding: the simulator accepts the trade, and every share count
    # equals its closed form exactly.
    assert "error" not in long_fraction_result, long_fraction_result
    assert long_fraction_result["order"] == [A, B, C]
    assert long_fraction_result["sold_exact"] is True
    assert long_fraction_result["after_exact"] is True
    assert long_fraction_result["weights"] == pytest.approx([20 / 63, 2 / 7, 25 / 63], **HAND)


def test_l1_the_scenario_hash_is_exact(long_fraction_result):
    assert "error" not in long_fraction_result, long_fraction_result
    assert long_fraction_result["base"] == HASH_A20_B5
    assert long_fraction_result["scenarios"] == {
        "current": HASH_A20_B5,
        "realloc:1": HASH_LONG_SCENARIO,
    }
