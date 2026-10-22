"""Display names for the metrics the tools emit (the metric registry of PLAN section 5).

A metric name is the quantity, with a ticker, ticker pair or trade appended where it has one
(`copilot.tools.field_metadata`): "annualized_volatility", "weight.TSLA", "correlation.A/B",
"trade.0.proceeds". `metric_label` turns one into the words a verified statement shows. The
registry is closed: a metric it does not know raises `UnknownMetric` instead of being shown raw, so
the verifier can refuse a statement the renderer could not name.

The benchmark's name comes from the result's context, and a trade's tickers from the result itself;
nothing here comes from the model.
"""

import re
from collections.abc import Mapping

_TICKER = re.compile(r"^[A-Z][A-Z.\-]{0,9}$")

_PLAIN = {
    "total_value": "total value",
    "annualized_volatility": "annualized volatility",
    "total_return": "total return",
    "annualized_return": "annualized return",
    "max_drawdown": "max drawdown",
    "largest_weight": "largest position weight",
    "top3_weight": "top-3 positions' combined weight",
    "hhi": "position concentration (HHI)",
    "effective_positions": "effective number of positions",
}
_BENCHMARK_METRICS = ("annualized_volatility", "total_return", "annualized_return", "max_drawdown")
_PER_TICKER = {
    "shares": "{} shares",
    "price": "{} price",
    "value": "{} market value",
    "weight": "{} weight",
    "risk_contribution": "{} risk contribution",
    "candidate_returns": "{} candidate daily returns",
    "valid_returns": "{} valid daily returns",
    "missing_returns": "{} missing daily returns",
}
_TRADE = {
    "shares_sold": "shares sold",
    "sell_price": "sell price",
    "proceeds": "proceeds",
    "shares_bought": "shares bought",
    "buy_price": "buy price",
}


class UnknownMetric(ValueError):
    pass


def _ticker(text: str, metric: str) -> str:
    if not _TICKER.match(text):
        raise UnknownMetric(f"no display name for metric {metric!r}")
    return text


def _trade_label(index: str, name: str, metric: str, results: Mapping) -> str:
    if not index.isdigit() or name not in _TRADE:
        raise UnknownMetric(f"no display name for metric {metric!r}")
    label = f"trade {int(index) + 1} {_TRADE[name]}"
    trades = results.get("trades")
    i = int(index)
    if isinstance(trades, list) and i < len(trades) and isinstance(trades[i], dict):
        sell, buy = trades[i].get("sell_ticker"), trades[i].get("buy_ticker")
        if isinstance(sell, str) and isinstance(buy, str):
            label += f" (sell {_ticker(sell, metric)}, buy {_ticker(buy, metric)})"
    return label


def _label(metric: str, benchmark: str, results: Mapping) -> str:
    if metric in _PLAIN:
        return _PLAIN[metric]
    if metric == "beta":
        return f"beta versus {benchmark}"
    if metric == "correlation":
        return f"correlation with {benchmark}"
    if metric.startswith("benchmark_") and metric.removeprefix("benchmark_") in _BENCHMARK_METRICS:
        return f"{benchmark} benchmark {_PLAIN[metric.removeprefix('benchmark_')]}"
    head, _, rest = metric.partition(".")
    if head in _PER_TICKER and rest:
        return _PER_TICKER[head].format(_ticker(rest, metric))
    if head == "correlation" and rest.count("/") == 1:
        a, b = rest.split("/")
        return f"correlation of {_ticker(a, metric)} and {_ticker(b, metric)}"
    if head == "trade":
        index, _, name = rest.partition(".")
        return _trade_label(index, name, metric, results)
    raise UnknownMetric(f"no display name for metric {metric!r}")


def metric_label(metric: str, *, benchmark: str, results: Mapping) -> str:
    """The display name of `metric`, capitalized; raises `UnknownMetric` for a metric not in the
    registry."""
    label = _label(metric, _ticker(benchmark, metric), results)
    return label[0].upper() + label[1:]
