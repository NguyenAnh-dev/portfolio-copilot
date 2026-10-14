"""Benchmark comparison on identical dates (PLAN section 6, "Benchmark comparison" row, the "Edge
cases" table, data rules 2 and 3).

    beta = cov(r_p, r_b) / var(r_b)       rho = cov(r_p, r_b) / sqrt(var(r_p) var(r_b))
    r_p,t = sum_i w_i r_i,t               sample statistics (ddof=1) over the risk window

`compare` is a pure function on data that is already aligned: `returns` is `Alignment.returns` and
`performance` is the `PerformanceResult`, both computed by the caller over the holdings AND the
benchmark together. The portfolio and the benchmark are therefore read from one frame and one
window, so every figure uses the same dates. The benchmark may be a holding or not be held at all.

The side-by-side numbers are those of the approved functions: `risk()` gives each side's annualized
volatility and `performance()` each side's growth path, total and annualized return and max
drawdown. Beta and correlation are computed here, EXACTLY from the stored float64 returns and
weights (every one is an integer over a power of two, so centring and the sums of products are
integer arithmetic), and rounded to float64 once at the output. A beta that does not fit in float64
is refused.

Zero variance is decided exactly, never with a tolerance:

* A benchmark whose returns are all equal: beta and correlation are None and the volatility is 0.
  BENCHMARK_ZERO_VARIANCE explains all three, so nothing else is said about the correlation.
* A portfolio whose float64 daily returns are all equal (`risk()`'s rule): its volatility is 0
  (ZERO_VARIANCE). Against a moving benchmark the covariance is exactly 0, so beta is 0.0, and the
  correlation is undefined: None, with UNDEFINED_CORRELATION naming the portfolio.

Warnings. The caller cannot recover a warning discarded in here (it never sees the internal
`risk()` calls), so every warning that explains a returned 0 or None is kept: ZERO_VARIANCE,
BENCHMARK_ZERO_VARIANCE and UNDEFINED_CORRELATION as above. Warnings of `align()` and
`performance_window()` stay on the objects the caller passed in and are not repeated. A constant
holding inside a moving portfolio affects no returned field and is not reported.

Error contract. Every refusal is a plain `ValueError`, and `compare()` returns finite numbers or
None: never inf or NaN. Checks run in this order and the first failure is raised:

1. The benchmark has no column in `returns` ("benchmark" and the ticker).
2. The columns of `returns` are not exactly the holdings plus the benchmark (the tickers named),
   or a column is duplicated.
3. Weights, rows, dates and values, exactly as `risk()` (Task 3.5) refuses them, for the holdings
   and then for the benchmark: a NaN is never dropped pairwise.
4. If `performance.window` is not None: the performance returns are missing, lack the benchmark
   column, or have different columns (as 1 and 2), or break the rules of `performance()` (Task 3.4).
5. A beta that does not fit in float64.

Inputs are never modified.
"""

import math
import operator
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

import numpy as np
import pandas as pd

from copilot.engine.alignment import EngineWarning, PerformanceResult
from copilot.engine.performance import Performance
from copilot.engine.performance import performance as compute_performance
from copilot.engine.risk import UNDEFINED_CORRELATION, ZERO_VARIANCE, risk

BENCHMARK_ZERO_VARIANCE = "BENCHMARK_ZERO_VARIANCE"


@dataclass(frozen=True, eq=False)
class Comparison:
    """The portfolio and the benchmark side by side, on the same dates.

    Volatilities, `beta` and `correlation` use the risk window; the performance fields use the
    performance window and are None when it is unavailable.
    """

    benchmark: str
    portfolio_volatility: float  # annualized
    benchmark_volatility: float  # annualized
    portfolio_performance: Performance | None
    benchmark_performance: Performance | None
    beta: float | None
    correlation: float | None
    warnings: tuple[EngineWarning, ...]


def _check_columns(
    columns: Sequence[str], weights: Mapping[str, float], benchmark: str, what: str
) -> None:
    if benchmark not in columns:
        raise ValueError(f"The {what} have no column for the benchmark {benchmark}.")
    duplicated = sorted({c for c in columns if list(columns).count(c) > 1})
    if duplicated:
        raise ValueError(f"The {what} have duplicate columns: {duplicated}.")
    expected = set(weights) | {benchmark}
    unexpected = sorted(set(columns) - expected)
    unreturned = sorted(set(weights) - set(columns))
    if unexpected or unreturned:
        raise ValueError(
            f"The {what} must have a column for each holding and the benchmark {benchmark} and "
            f"no others; unexpected columns {unexpected}, holdings with no returns {unreturned}."
        )


def _exact_integers(numbers) -> tuple[list[int], int]:
    """Finite floats as integers over one power-of-two scale: x = X / scale, exactly."""
    ratios = [float(x).as_integer_ratio() for x in numbers]  # each denominator is a power of 2
    scale = max(denominator for _, denominator in ratios)
    return [numerator * (scale // denominator) for numerator, denominator in ratios], scale


def _beta_and_correlation(
    weights: Sequence[float], holdings: np.ndarray, benchmark: np.ndarray
) -> tuple[float, float]:
    """Exact beta and correlation of sum_i w_i r_i against the benchmark, rounded once.

    With n rows, P_t and B_t the integer returns (over the scales ws x rs and rs), the centred
    integers are dP_t = n P_t - sum P and dB_t = n B_t - sum B. The common factor
    n^2 (n - 1) cancels and the scales reduce to
        beta = sum(dP dB) / (ws x sum(dB^2))      rho^2 = sum(dP dB)^2 / (sum(dP^2) sum(dB^2))
    The portfolio must not be constant and the benchmark must not be constant.
    """
    n, k = holdings.shape
    flat, return_scale = _exact_integers(np.concatenate([holdings.T.ravel(), benchmark]))
    columns = [flat[i * n : (i + 1) * n] for i in range(k)]
    bench = flat[k * n :]
    weight_ints, weight_scale = _exact_integers(weights)

    port = [
        sum(w * column[t] for w, column in zip(weight_ints, columns, strict=True)) for t in range(n)
    ]
    total_port, total_bench = sum(port), sum(bench)
    d_port = [n * x - total_port for x in port]
    d_bench = [n * x - total_bench for x in bench]
    sxy = sum(map(operator.mul, d_port, d_bench))
    sxx = sum(x * x for x in d_port)
    syy = sum(x * x for x in d_bench)
    if sxx == 0 or syy == 0:  # callers have excluded constant series; never divide by zero
        raise ValueError("A numerical failure: a variance that should be positive is 0.")

    try:
        beta = float(Fraction(sxy, weight_scale * syy))
    except OverflowError:
        raise ValueError("The beta does not fit in float64 for these returns.") from None
    if sxy == 0:
        return beta, 0.0
    # |rho| = sqrt(ratio) with ratio <= 1 (Cauchy-Schwarz). The sign is read from the integer, which
    # can be far above float64; the magnitude is square-rooted without first rounding the ratio.
    magnitude = _exact_sqrt(Fraction(sxy * sxy, sxx * syy))
    if magnitude == 0.0:  # |rho| below the smallest float64: a plain 0.0, never -0.0
        return beta, 0.0
    return beta, magnitude if sxy > 0 else -magnitude


def _exact_sqrt(value: Fraction) -> float:
    """sqrt(value) as a float64, for an exact 0 < value <= 1 that may itself be below float64.

    value = 4^k x m with m in (1/2, 4), so sqrt(value) = 2^k x sqrt(m). k comes from the bit
    lengths of the numerator and denominator. m is formed exactly, rounded to float64 once and
    square-rooted once, and the scaling by 2^k is exact for a normal result (a subnormal one can
    round once more). A ratio below 4.9e-324 would already be 0.0 as a float64 although its root
    (as small as about 1e-162) is an ordinary number. A root below the smallest float64 gives 0.0.
    """
    k = (value.numerator.bit_length() - value.denominator.bit_length()) // 2
    m = value / (1 << (2 * k)) if k >= 0 else value * (1 << (-2 * k))
    return math.ldexp(math.sqrt(float(m)), k)


def compare(
    weights: Mapping[str, float],
    benchmark: str,
    returns: pd.DataFrame,
    performance: PerformanceResult,
) -> Comparison:
    """Volatility, performance, beta and correlation of the portfolio against `benchmark`.

    See the module docstring for the formulas, the zero-variance rules, the warnings and the
    order of the checks.
    """
    columns = [str(c) for c in returns.columns]
    _check_columns(columns, weights, benchmark, "returns")
    perf_columns: list[str] = []
    if performance.window is not None:
        if performance.returns is None:
            raise ValueError("The performance window has no returns.")
        perf_columns = [str(c) for c in performance.returns.columns]
        _check_columns(perf_columns, weights, benchmark, "performance returns")

    held = [c for c in columns if c in weights]
    portfolio_risk = risk(weights, returns[held])
    benchmark_risk = risk({benchmark: 1.0}, returns[[benchmark]])
    portfolio_constant = any(w.code == ZERO_VARIANCE for w in portfolio_risk.warnings)
    benchmark_constant = any(w.code == ZERO_VARIANCE for w in benchmark_risk.warnings)

    warnings: list[EngineWarning] = []
    if portfolio_constant:
        warnings.append(
            EngineWarning(
                ZERO_VARIANCE,
                "The portfolio's daily returns do not vary over the risk window, so its "
                "volatility is 0.",
            )
        )
    beta: float | None
    correlation: float | None
    if benchmark_constant:
        beta = correlation = None
        warnings.append(
            EngineWarning(
                BENCHMARK_ZERO_VARIANCE,
                f"The benchmark {benchmark} has constant returns over the risk window, so its "
                f"volatility is 0 and beta and correlation are undefined.",
            )
        )
    elif portfolio_constant:
        beta, correlation = 0.0, None  # cov(r_p, r_b) is exactly 0; the correlation is 0 / 0
        warnings.append(
            EngineWarning(
                UNDEFINED_CORRELATION,
                f"The correlation with {benchmark} is undefined because the portfolio's returns "
                f"do not vary over the risk window. Beta is 0.",
            )
        )
    else:
        beta, correlation = _beta_and_correlation(
            [weights[c] for c in held],
            returns[held].to_numpy(dtype="float64"),
            returns[benchmark].to_numpy(dtype="float64"),
        )

    portfolio_performance = benchmark_performance = None
    if performance.window is not None:
        frame = performance.returns
        portfolio_performance = compute_performance(
            weights, performance.window, frame[[c for c in perf_columns if c in weights]]
        )
        benchmark_performance = compute_performance(
            {benchmark: 1.0}, performance.window, frame[[benchmark]]
        )

    return Comparison(
        benchmark=benchmark,
        portfolio_volatility=portfolio_risk.volatility,
        benchmark_volatility=benchmark_risk.volatility,
        portfolio_performance=portfolio_performance,
        benchmark_performance=benchmark_performance,
        beta=beta,
        correlation=correlation,
        warnings=tuple(warnings),
    )
