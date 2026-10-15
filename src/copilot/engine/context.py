"""Analysis context and versioning (PLAN section 5, "Analysis context and versioning").

Every engine entry point returns three kinds of identifier:

* `base_portfolio_hash` - the saved holdings (tickers and shares) when the analysis began. A result
  is stale when this no longer matches the current saved holdings.
* `scenarios` - scenario_id ("current", "realloc:<n>") -> scenario_hash, the same hash of the
  holdings actually analyzed. For "current" it equals the base hash.
* `AnalysisContext` - the calculation context: data version, valuation session, both windows,
  benchmark and assumptions, identified by `context_id`.

Holdings hash. SHA-256 (lowercase hex) of the UTF-8 compact JSON

    {"v":1,"holdings":[[ticker,"p/q"], ...]}

sorted by ticker, with shares as the exact reduced fraction p/q ("20/1", "3/2"). Ids, timestamps
and holding order do not count. An empty portfolio has a hash. Duplicate tickers raise ValueError.

Size guard. Shares >= 10**1000 raise ValueError naming the ticker, decided before any Fraction or
int of the shares is built: from `Decimal.adjusted()` for a Decimal, by an integer comparison for
a Fraction. Valued holdings are always below 2**2098 < 10**632, so no holding the engine can value
is refused. The guard bounds magnitude, not digit count: a reallocation's exact Fraction shares can
have numerators and denominators of any length (trade amounts have no length limit), so the digits
are written through `Decimal`, which is exact and not subject to Python's int-to-str digit limit.
That process-wide limit is never changed.

Context id. SHA-256 (lowercase hex) of `json.dumps(payload, separators=(",", ":"),
ensure_ascii=True)`, where payload has exactly these keys in this order: "v" (1), "data_version"
([[ticker, fetch_id, source, fetched_at], ...] sorted by ticker), "valuation_session"
("YYYY-MM-DD"), "performance_window" ([start, end, sessions] or null), "risk_window" ([start, end,
observations] or null), "benchmark", "assumptions" (list). fetched_at is written in UTC with fixed
microseconds, so the same instant in any timezone gives the same id. Holdings are not part of the
context: that is what the base and scenario hashes are for.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction

from copilot.domain import Holding
from copilot.engine.alignment import EngineWarning, PerformanceWindow, RiskWindow

MAX_HASHABLE_SHARES_EXPONENT = 1000  # shares must be < 10**1000
FORMAT_VERSION = 1


@dataclass(frozen=True)
class DataVersion:
    """One ticker's price data: the fetch it came from.

    `fetched_at` must be timezone-aware (a naive one raises ValueError, because `astimezone` would
    read it as the machine's local time and make the context id depend on the machine) and is held
    in UTC, so the same instant in any timezone gives the same value.
    """

    ticker: str
    fetch_id: str
    source: str
    fetched_at: datetime

    def __post_init__(self) -> None:
        if self.fetched_at.tzinfo is None or self.fetched_at.utcoffset() is None:
            raise ValueError(f"fetched_at of {self.ticker} must be timezone-aware")
        object.__setattr__(self, "fetched_at", self.fetched_at.astimezone(UTC))


@dataclass(frozen=True)
class AnalysisContext:
    context_id: str
    data_version: tuple[DataVersion, ...]  # every involved ticker, sorted by ticker
    valuation_session: date
    performance_window: PerformanceWindow | None
    risk_window: RiskWindow | None
    benchmark: str
    assumptions: tuple[str, ...]


@dataclass(frozen=True, eq=False)
class EngineResult[T]:
    base_portfolio_hash: str
    scenarios: dict[str, str]  # scenario_id -> scenario_hash
    context: AnalysisContext
    result: T
    warnings: tuple[EngineWarning, ...]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def _digits(n: int) -> str:
    """Decimal digits of a non-negative int of any length, exactly, without `str(int)` (which is
    subject to the process-wide int-to-str digit limit)."""
    return format(Decimal(n), "f")


def _too_large(ticker: str) -> ValueError:
    return ValueError(
        f"The shares of {ticker} are at least 10**{MAX_HASHABLE_SHARES_EXPONENT}, too large to "
        "hash; no holding the engine can value is this large."
    )


def _exact_shares(ticker: str, shares: Decimal | Fraction) -> Fraction:
    """The shares as an exact Fraction, refusing >= 10**1000 before any conversion."""
    if isinstance(shares, Decimal):
        if shares.adjusted() >= MAX_HASHABLE_SHARES_EXPONENT:
            raise _too_large(ticker)
        return Fraction(shares)
    if shares.numerator >= shares.denominator * 10**MAX_HASHABLE_SHARES_EXPONENT:
        raise _too_large(ticker)
    return shares


def holdings_hash(positions: Iterable[tuple[str, Decimal | Fraction]]) -> str:
    """The hash of (ticker, exact shares) pairs; see the module docstring."""
    positions = list(positions)
    tickers = [t for t, _ in positions]
    duplicated = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicated:
        raise ValueError(f"duplicate holdings: {duplicated}")
    pairs = []
    for ticker, shares in sorted(positions, key=lambda p: p[0]):
        exact = _exact_shares(ticker, shares)
        pairs.append([ticker, f"{_digits(exact.numerator)}/{_digits(exact.denominator)}"])
    return _sha256(_canonical({"v": FORMAT_VERSION, "holdings": pairs}))


def base_portfolio_hash(holdings: Sequence[Holding]) -> str:
    """The hash of the saved holdings' tickers and shares (freshness)."""
    return holdings_hash((h.ticker, h.shares) for h in holdings)


def data_version_entry(
    ticker: str, fetch_id: str, source: str, fetched_at: datetime
) -> DataVersion:
    """A DataVersion with `fetched_at` in UTC; a naive `fetched_at` raises ValueError."""
    return DataVersion(ticker, fetch_id, source, fetched_at)


def _window(window: PerformanceWindow | RiskWindow | None, count: int | None) -> list | None:
    if window is None:
        return None
    return [window.start.isoformat(), window.end.isoformat(), count]


def build_context(
    data_version: Sequence[DataVersion],
    valuation_session: date,
    performance_window: PerformanceWindow | None,
    risk_window: RiskWindow | None,
    benchmark: str,
    assumptions: Sequence[str],
) -> AnalysisContext:
    """An AnalysisContext whose context_id is the hash of its canonical text."""
    data_version = tuple(sorted(data_version, key=lambda d: d.ticker))
    assumptions = tuple(assumptions)
    payload = {
        "v": FORMAT_VERSION,
        "data_version": [
            [
                d.ticker,
                d.fetch_id,
                d.source,
                d.fetched_at.astimezone(UTC).isoformat(timespec="microseconds"),
            ]
            for d in data_version
        ],
        "valuation_session": valuation_session.isoformat(),
        "performance_window": _window(
            performance_window, None if performance_window is None else performance_window.sessions
        ),
        "risk_window": _window(
            risk_window, None if risk_window is None else risk_window.observations
        ),
        "benchmark": benchmark,
        "assumptions": list(assumptions),
    }
    return AnalysisContext(
        context_id=_sha256(_canonical(payload)),
        data_version=data_version,
        valuation_session=valuation_session,
        performance_window=performance_window,
        risk_window=risk_window,
        benchmark=benchmark,
        assumptions=assumptions,
    )
