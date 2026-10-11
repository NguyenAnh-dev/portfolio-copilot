"""Risk over the risk window (PLAN section 6, "Annualized volatility" and "Risk contribution" rows,
the "Edge cases" table, data rules 2 and 3).

    S          = daily sample covariance, ddof=1          S_ij = sum_t d_i,t d_j,t / (n - 1)
    volatility = sqrt(w' S w) x sqrt(252)
    RC_i       = w_i (S w)_i / (w' S w)                  sum_i RC_i = 1
    rho_ij     = S_ij / sqrt(S_ii S_jj)

where d_i,t = r_i,t - mean_i are the deviations. `returns` is `Alignment.returns` from
`copilot.engine.alignment`: one row per common return date, which need not be consecutive sessions.
The 60-observation minimum belongs to `align()`; this function needs two rows for ddof=1.

With D the deviation matrix, w' S w = |D w|^2 / (n - 1) and (S w)_i = d_i . (D w) / (n - 1).
Volatility and risk contributions are computed EXACTLY from the stored float64 inputs: every
return and weight is an integer over a power of two, so the centering, the portfolio deviations
D w, each (S w)_i and w' S w are integer sums with no rounding, and only finished results are
rounded to float64, at the output. Each RC_i divides by the exact variance. The volatility
sqrt(252 x w' S w) is taken by exponent scaling (`_exact_sqrt`), never by first rounding 252 x the
variance to float64, so a volatility that fits in float64 is reported even when the variance
itself would overflow or underflow; a subnormal volatility may round once more when scaled.
Holdings that nearly cancel leave a small D w; in float64 the large cross terms of d_i . (D w)
cancel only up to their rounding error, which can swamp the small true sum (the reviewer's 1e-14
residual moved RC_A from 1 to 0.9999915). Contributions are never rescaled, so a negative RC, or
any departure of sum RC from 1, is reported as it is. The reported covariance matrix and the
correlations remain float64 estimates.

Zero variance is decided exactly, never with a tolerance, and separately for tickers and for the
portfolio:

* A ticker whose returns are all equal has zero variance. Its deviations are set to exactly 0, so
  its covariance row and column are 0 and its RC is 0. Its correlations are None, and
  UNDEFINED_CORRELATION names it. (The computed mean of a constant column can differ from the
  value by rounding, so its naive variance is not always 0.0.)
* A portfolio whose daily returns r_p,t = sum_i w_i r_i,t (float64) are all equal has zero
  variance: volatility is 0, RC is None and ZERO_VARIANCE is raised. No division is attempted.
  The holdings' covariance is reported as computed.

Error contract. Every refusal is a plain `ValueError`, and `risk()` returns finite numbers or None:
never inf or NaN. Checks run in this order and the first failure is raised:

1. Weights: a non-finite weight (ticker, "non-finite"); a negative weight (ticker, "negative");
   tickers that differ from the return columns (the tickers); |sum(w) - 1| > 1e-9 ("sum").
   Weights are matched by ticker, used as given (not renormalized), and a weight of 0 is valid.
2. Rows: fewer than two ("at least two").
3. Dates: a duplicate date ("duplicate" and the date).
4. Values, in date order then column order, for every column whatever its weight: NaN (ticker and
   date); +/-inf (ticker, date, "non-finite").
5. Covariance: an entry that does not fit in float64 ("covariance").
6. A portfolio whose float64 daily returns are not all equal but whose variance is <= 0
   ("numerical" and "variance"). This is never reported as ZERO_VARIANCE. The exact variance is 0
   only when rounding in the float64 portfolio returns made equal returns look different. A
   non-constant ticker whose float64 variance is <= 0, a volatility that does not fit in float64
   (above it, or rounding to 0.0), or a risk contribution that does not fit in float64, is refused
   the same way. The exact variance itself need not fit in float64.

Inputs are never modified.
"""

import math
import operator
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

import numpy as np
import pandas as pd

from copilot.engine.alignment import EngineWarning

TRADING_DAYS_PER_YEAR = 252
WEIGHT_SUM_TOLERANCE = 1e-9  # absolute, on |sum(w) - 1|

ZERO_VARIANCE = "ZERO_VARIANCE"
UNDEFINED_CORRELATION = "UNDEFINED_CORRELATION"


@dataclass(frozen=True, eq=False)
class Risk:
    """Risk over the risk window. Keys and covariance labels follow the return-column order."""

    covariance: pd.DataFrame  # daily sample covariance, ddof=1
    volatility: float  # annualized
    risk_contributions: dict[str, float] | None  # None when the portfolio variance is zero
    correlations: dict[str, dict[str, float | None]]  # None where a ticker has zero variance
    warnings: tuple[EngineWarning, ...]


def _label(ts) -> str:
    if isinstance(ts, pd.Timestamp) and ts == ts.normalize():
        return ts.date().isoformat()
    return str(ts)


def _check_weights(weights: Mapping[str, float], columns: list[str]) -> None:
    for ticker, weight in weights.items():
        if not math.isfinite(weight):
            raise ValueError(f"The weight for {ticker} is non-finite ({weight}).")
    for ticker, weight in weights.items():
        if weight < 0:
            raise ValueError(f"The weight for {ticker} is negative ({weight}).")
    duplicated = sorted({c for c in columns if columns.count(c) > 1})
    if duplicated:
        raise ValueError(f"Duplicate return columns: {duplicated}.")
    unweighted = sorted(set(columns) - set(weights))
    unmatched = sorted(set(weights) - set(columns))
    if unweighted or unmatched:
        raise ValueError(
            f"Weights and return columns must name the same tickers; no weight for {unweighted}, "
            f"no returns for {unmatched}."
        )
    try:
        total = math.fsum(weights.values())
    except OverflowError:  # finite weights whose sum exceeds float64
        raise ValueError(
            f"The weights sum to more than float64 can hold, not 1 "
            f"(tolerance {WEIGHT_SUM_TOLERANCE:g})."
        ) from None
    if abs(total - 1.0) > WEIGHT_SUM_TOLERANCE:
        raise ValueError(
            f"The weights sum to {total!r}, not 1 (tolerance {WEIGHT_SUM_TOLERANCE:g})."
        )


def _check_rows(returns: pd.DataFrame) -> None:
    if len(returns) < 2:
        raise ValueError(
            f"The returns have {len(returns)} row(s); at least two are needed for a sample "
            f"covariance."
        )
    duplicated = returns.index[returns.index.duplicated()]
    if len(duplicated):
        raise ValueError(f"The returns contain a duplicate date: {_label(duplicated.min())}.")


def _values(returns: pd.DataFrame) -> np.ndarray:
    """Every return must be one finite number, checked in date order then column order."""
    try:
        values = returns.to_numpy(dtype="float64", copy=True)
    except (TypeError, ValueError):
        raise ValueError("The returns must be numeric.") from None
    for row, column in zip(*np.nonzero(~np.isfinite(values)), strict=True):
        ticker, when = returns.columns[column], _label(returns.index[row])
        if np.isnan(values[row, column]):
            raise ValueError(f"{ticker} has no return on {when} (a gap).")
        raise ValueError(f"{ticker}'s return on {when} is non-finite ({values[row, column]}).")
    return values


def _exact_integers(numbers) -> tuple[list[int], int]:
    """Finite floats as integers over one power-of-two scale: x = X / scale, exactly."""
    ratios = [float(x).as_integer_ratio() for x in numbers]  # each denominator is a power of 2
    scale = max(denominator for _, denominator in ratios)
    return [numerator * (scale // denominator) for numerator, denominator in ratios], scale


def _exact_centred(values: np.ndarray) -> tuple[list[list[int]], int]:
    """Exact deviations of each column, scaled: d_i,t = D_i,t / (n x scale), D_i,t an integer.

    n x (x_t - mean) = n x_t - sum(x), so centring needs no division and no rounding. A constant
    column gives D = 0 exactly.
    """
    n, k = values.shape
    flat, scale = _exact_integers(values.T.ravel())
    centred = []
    for i in range(k):
        column = flat[i * n : (i + 1) * n]
        total = sum(column)
        centred.append([n * x - total for x in column])
    return centred, scale


def _portfolio_variance(portfolio_deviations: list[int], denominator: int) -> Fraction:
    """Exact daily sample variance of the portfolio, |D w|^2 / (n - 1).

    `portfolio_deviations` are the integers P_t with d_p,t = P_t / unit, and `denominator` is
    unit^2 x (n - 1).
    """
    return Fraction(sum(p * p for p in portfolio_deviations), denominator)


def _numerical_failure(what: str) -> ValueError:
    return ValueError(
        f"A numerical failure: {what}, although the returns vary. The variance cannot be "
        f"computed reliably in float64 for these inputs."
    )


def _to_float(value: Fraction, what: str) -> float:
    """The float64 nearest to an exact result; one that does not fit in float64 is refused."""
    try:
        return float(value)
    except OverflowError:
        raise _numerical_failure(f"{what} does not fit in float64") from None


def _exact_sqrt(value: Fraction, what: str) -> float:
    """sqrt(value) as a float64, for an exact value > 0 that may itself not fit in float64.

    value = 4^k x m with m in (1/2, 4), so sqrt(value) = 2^k x sqrt(m). k comes from the bit
    lengths of the numerator and denominator and is negative for a value below 1. m is formed
    exactly, rounded to float64 once and square-rooted once, and the scaling by 2^k is exact for
    a normal result. A result in the subnormal range (below about 2.2e-308) can round once more
    when it is scaled. A result above float64 or one that rounds to 0.0 is refused.
    """
    k = (value.numerator.bit_length() - value.denominator.bit_length()) // 2
    m = value / (1 << (2 * k)) if k >= 0 else value * (1 << (-2 * k))
    try:
        result = math.ldexp(math.sqrt(float(m)), k)
    except OverflowError:
        raise _numerical_failure(f"{what} does not fit in float64") from None
    if result == 0.0:
        raise _numerical_failure(f"{what} is below the smallest float64")
    return result


def risk(weights: Mapping[str, float], returns: pd.DataFrame) -> Risk:
    """Daily covariance, annualized volatility, risk contributions and correlations.

    See the module docstring for the formulas, the zero-variance rules and the order of the checks.
    """
    columns = [str(c) for c in returns.columns]
    _check_weights(weights, columns)
    _check_rows(returns)
    values = _values(returns)
    n = values.shape[0]
    w = np.array([weights[c] for c in columns], dtype="float64")

    constant = [bool(np.all(values[:, i] == values[0, i])) for i in range(len(columns))]
    with np.errstate(all="ignore"):  # overflow is reported as a non-finite covariance below
        deviations = values - values.mean(axis=0)
        deviations[:, constant] = 0.0
        covariance = deviations.T @ deviations / (n - 1)
    if not np.all(np.isfinite(covariance)):
        raise ValueError("The covariance does not fit in float64 for these returns.")
    for i, ticker in enumerate(columns):
        if not constant[i] and covariance[i, i] <= 0.0:
            raise _numerical_failure(f"the computed variance of {ticker} is {covariance[i, i]!r}")

    warnings: list[EngineWarning] = []

    portfolio_returns = values @ w
    if np.all(portfolio_returns == portfolio_returns[0]):
        volatility = 0.0
        risk_contributions = None
        warnings.append(
            EngineWarning(
                ZERO_VARIANCE,
                "The portfolio's daily returns do not vary over the risk window, so its "
                "volatility is 0 and risk contributions are undefined.",
            )
        )
    else:
        # Exact from here on: d_i,t = D_i,t / (n x scale), w_i = W_i / weight_scale and
        # d_p,t = sum_i w_i d_i,t = P_t / unit. Results are rounded to float64 only at the end.
        centred, scale = _exact_centred(values)
        weight_ints, weight_scale = _exact_integers(w)
        unit = weight_scale * n * scale
        portfolio = [0] * n
        for weight, column in zip(weight_ints, centred, strict=True):
            if weight:
                portfolio = [p + weight * d for p, d in zip(portfolio, column, strict=True)]

        variance = _portfolio_variance(portfolio, unit * unit * (n - 1))
        if not variance > 0:
            raise _numerical_failure(f"the computed portfolio variance is {variance!r}")
        volatility = _exact_sqrt(Fraction(variance) * TRADING_DAYS_PER_YEAR, "the volatility")

        # (S w)_i = d_i . d_p / (n - 1) = (D_i . P) / (n x scale x unit x (n - 1))
        marginal_denominator = n * scale * unit * (n - 1)
        risk_contributions = {}
        for ticker, weight, column in zip(columns, weight_ints, centred, strict=True):
            marginal = Fraction(sum(map(operator.mul, column, portfolio)), marginal_denominator)
            contribution = Fraction(weight, weight_scale) * marginal / variance
            risk_contributions[ticker] = _to_float(
                contribution, f"the risk contribution of {ticker}"
            )

    scale = np.sqrt(np.diag(covariance))
    correlations = {
        a: {
            b: None if constant[i] or constant[j] else float(covariance[i, j] / scale[i] / scale[j])
            for j, b in enumerate(columns)
        }
        for i, a in enumerate(columns)
    }
    undefined = [c for c, k in zip(columns, constant, strict=True) if k]
    if undefined:
        warnings.append(
            EngineWarning(
                UNDEFINED_CORRELATION,
                f"Correlations are undefined for {', '.join(undefined)}: the returns do not vary "
                f"over the risk window. Covariance terms are 0.",
            )
        )

    return Risk(
        covariance=pd.DataFrame(covariance, index=columns, columns=columns),
        volatility=volatility,
        risk_contributions=risk_contributions,
        correlations=correlations,
        warnings=tuple(warnings),
    )
