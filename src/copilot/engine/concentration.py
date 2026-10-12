"""Position concentration (PLAN section 6, "Position concentration" row and its labeling rules).

    HHI                 = sum_i w_i^2
    effective positions = 1 / HHI
    largest             = max_i w_i
    top-3               = sum of the three largest w_i

`weights` maps ticker -> weight, the same shape `risk()` takes, so the current portfolio
(`{p.ticker: p.weight for p in valuation.positions}`) and any what-if scenario use one function.
Only the weights are read: no returns, windows or valuation session are involved.

Effective positions is a real-valued concentration measure, not a count of holdings. It equals the
number of positive weights only when those weights are equal; three positions weighted 0.9, 0.05
and 0.05 are about 1.23 effective positions. A zero weight adds nothing to the HHI, so it adds
nothing to any of the four results. These describe position concentration only: ETF overlap and
sector exposure are not included, and there is no overall diversification score. That disclosure
belongs to the UI and the assistant, not to this module.

The top-3 weight is the sum of the three largest weights wherever they sit in the mapping; ties at
the boundary do not change the sum, and with fewer than three holdings it is the sum of all of them.

Weights must be non-empty, finite, non-negative and sum to 1 within 1e-9 (absolute), as in
`risk()`. They are used as given: not renormalized, and no result is clamped, so a sum slightly
off 1 shows through (weights 0.5 and 0.5 + 5e-10 give an HHI of 0.5000000005). The usual bounds
(1/n <= HHI <= 1, 1 <= effective positions <= n, largest^2 <= HHI <= largest) assume the weights
sum exactly to 1, so they can be exceeded by a tiny amount.

Arithmetic is plain float64, summed with `math.fsum`. Weights are at most about 1, so squares
cannot overflow, and the square of a tiny weight may underflow to 0 harmlessly because the HHI is
at least about 1/n.

Error contract. Every refusal is a plain `ValueError`. Checks run in this order and the first
failure is raised:

1. An empty mapping ("at least one").
2. A non-finite weight (ticker, "non-finite"), checked over all weights.
3. A negative weight (ticker, "negative"), checked over all weights.
4. |sum - 1| > 1e-9, including a sum that overflows float64 ("sum").

Inputs are never modified.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

WEIGHT_SUM_TOLERANCE = 1e-9  # absolute, on |sum(w) - 1|; the same as in `copilot.engine.risk`
TOP_N = 3


@dataclass(frozen=True)
class Concentration:
    """Position concentration of a set of weights."""

    largest_weight: float
    top3_weight: float
    hhi: float
    effective_positions: float  # 1 / hhi


def _check_weights(weights: Mapping[str, float]) -> list[float]:
    if not weights:
        raise ValueError("The weights are empty; at least one weight is required.")
    values = [float(w) for w in weights.values()]
    for ticker, weight in zip(weights, values, strict=True):
        if not math.isfinite(weight):
            raise ValueError(f"The weight for {ticker} is non-finite ({weight}).")
    for ticker, weight in zip(weights, values, strict=True):
        if weight < 0:
            raise ValueError(f"The weight for {ticker} is negative ({weight}).")
    try:
        total = math.fsum(values)
    except OverflowError:  # finite weights whose sum exceeds float64
        raise ValueError(
            f"The weights sum to more than float64 can hold, not 1 "
            f"(tolerance {WEIGHT_SUM_TOLERANCE:g})."
        ) from None
    if abs(total - 1.0) > WEIGHT_SUM_TOLERANCE:
        raise ValueError(
            f"The weights sum to {total!r}, not 1 (tolerance {WEIGHT_SUM_TOLERANCE:g})."
        )
    return values


def concentration(weights: Mapping[str, float]) -> Concentration:
    """Largest weight, top-3 weight, HHI and effective positions of `weights`.

    See the module docstring for the formulas, the validation order and what is not claimed.
    """
    values = _check_weights(weights)
    hhi = math.fsum(w * w for w in values)
    return Concentration(
        largest_weight=max(values),
        top3_weight=math.fsum(sorted(values, reverse=True)[:TOP_N]),
        hhi=hhi,
        effective_positions=1.0 / hhi,
    )
