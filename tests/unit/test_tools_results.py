"""Tool results: hand-worked values, engine agreement, and field metadata for every figure."""

import json
from decimal import Decimal

import pytest
from tools_support import (
    HAND,
    TOOLS_NOW,
    FlatProvider,
    assert_close,
    make_registry,
    make_service,
)

from copilot.domain import Holding
from copilot.engine.analysis import _years_before, run_analysis, run_comparison, run_reallocation
from copilot.engine.context import holdings_hash
from copilot.market_data.calendar import latest_completed_session
from copilot.market_data.provider import PriceSeries
from copilot.market_data.synthetic_provider import SyntheticProvider
from copilot.tools.field_metadata import FieldMeta, iter_null_paths, iter_numeric_paths

LATEST = latest_completed_session(TOOLS_NOW)

FLAT_PRICES = {"EVCO.DEMO": 40.0, "BOND.DEMO": 20.0, "IDX.DEMO": 50.0}
HALF_EVCO_TO_IDX = {
    "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}]
}


def _flat_registry():
    holdings = [
        Holding(ticker="EVCO.DEMO", shares="200"),
        Holding(ticker="BOND.DEMO", shares="100"),
    ]
    return make_registry(holdings, make_service(FlatProvider(FLAT_PRICES)))


# --- hand-worked values ---------------------------------------------------------------------------
# EVCO 200 x 40 = 8000 and BOND 100 x 20 = 2000, total 10000, weights 0.8 and 0.2.
# Selling half the EVCO sells 100 shares for 4000 and buys 80 IDX at 50, so after: EVCO 4000,
# BOND 2000, IDX 4000 (weights 0.4, 0.2, 0.4). HHI 0.8^2 + 0.2^2 = 0.68 and 0.4^2 + 0.2^2 + 0.4^2
# = 0.36, so effective positions are 1/0.68 = 1.470588... and 1/0.36 = 2.777777...


def test_the_summary_reports_the_hand_worked_holdings():
    result = _flat_registry().dispatch("get_portfolio_summary", {})

    assert result.ok
    assert_close(
        result.results,
        {
            "total_value": 10000.0,
            "shares": {"EVCO.DEMO": 200.0, "BOND.DEMO": 100.0},
            "price": {"EVCO.DEMO": 40.0, "BOND.DEMO": 20.0},
            "value": {"EVCO.DEMO": 8000.0, "BOND.DEMO": 2000.0},
            "weight": {"EVCO.DEMO": 0.8, "BOND.DEMO": 0.2},
        },
        HAND,
    )
    assert result.fields["weight.EVCO.DEMO"] == FieldMeta(
        "weight.EVCO.DEMO", "pct", "current", "valuation"
    )
    assert result.fields["total_value"] == FieldMeta("total_value", "usd", "current", "valuation")
    assert result.fields["shares.BOND.DEMO"] == FieldMeta(
        "shares.BOND.DEMO", "shares", "current", "valuation"
    )
    assert result.context.valuation_session == LATEST
    assert result.context.risk_window is None and result.context.performance_window is None


def test_the_simulation_reports_the_hand_worked_trade_and_before_after_figures():
    result = _flat_registry().dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    assert result.ok
    trade = result.results["trades"][0]
    assert_close(
        trade,
        {
            "shares_sold": 100.0,
            "sell_price": 40.0,
            "proceeds": 4000.0,
            "shares_bought": 80.0,
            "buy_price": 50.0,
            "sell_ticker": "EVCO.DEMO",
            "buy_ticker": "IDX.DEMO",
        },
        HAND,
    )
    before, after = result.results["before"], result.results["after"]
    assert_close([before["total_value"], after["total_value"]], [10000.0, 10000.0], HAND)
    assert_close(before["weight"], {"EVCO.DEMO": 0.8, "BOND.DEMO": 0.2}, HAND)
    assert_close(after["weight"], {"EVCO.DEMO": 0.4, "BOND.DEMO": 0.2, "IDX.DEMO": 0.4}, HAND)
    assert_close(after["shares"], {"EVCO.DEMO": 100.0, "BOND.DEMO": 100.0, "IDX.DEMO": 80.0}, HAND)
    assert_close([before["largest_weight"], after["largest_weight"]], [0.8, 0.4], HAND)
    assert_close([before["hhi"], after["hhi"]], [0.68, 0.36], HAND)
    assert_close(
        [before["effective_positions"], after["effective_positions"]], [1 / 0.68, 1 / 0.36], HAND
    )


def test_the_simulation_scenario_hashes_identify_the_holdings_before_and_after():
    result = _flat_registry().dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    expected_before = holdings_hash([("EVCO.DEMO", Decimal(200)), ("BOND.DEMO", Decimal(100))])
    expected_after = holdings_hash(
        [("EVCO.DEMO", Decimal(100)), ("BOND.DEMO", Decimal(100)), ("IDX.DEMO", Decimal(80))]
    )
    assert result.base_portfolio_hash == expected_before
    assert result.scenarios["current"].scenario_hash == expected_before
    assert result.scenarios["realloc:1"].scenario_hash == expected_after
    assert result.scenarios["current"].label and result.scenarios["realloc:1"].label


def test_one_context_serves_both_sides_of_a_simulation():
    result = _flat_registry().dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)
    context = result.to_dict()["context"]

    assert context["valuation_session"] == LATEST.isoformat()
    assert context["benchmark"] == "IDX.DEMO"
    assert context["risk_window"]["observations"] == 751
    assert context["performance_window"]["sessions"] == 752
    assert any("No fees, taxes or slippage" in a for a in context["assumptions"])
    assert {d["ticker"] for d in context["data_version"]} == set(FLAT_PRICES)
    assert len(context["context_id"]) == 64


def test_engine_warnings_that_explain_a_zero_or_missing_figure_reach_the_envelope():
    registry = _flat_registry()

    analysis = registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"})
    comparison = registry.dispatch("compare_with_benchmark", {"lookback": "1y"})
    simulation = registry.dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    assert {"ZERO_VARIANCE", "UNDEFINED_CORRELATION"} <= {w.code for w in analysis.warnings}
    assert {"ZERO_VARIANCE", "BENCHMARK_ZERO_VARIANCE"} <= {w.code for w in comparison.warnings}
    scoped = [w.message for w in simulation.warnings if w.code == "UNDEFINED_CORRELATION"]
    assert sorted(m.split(":")[0] for m in scoped) == ["After", "Before"]


# --- agreement with the engine --------------------------------------------------------------------


def _series(service, holdings, extra, years):
    tickers = list(dict.fromkeys([h.ticker for h in holdings] + extra + ["IDX.DEMO"]))
    return service.get_series(tickers, _years_before(LATEST, years), LATEST)


def test_risk_figures_are_the_engines_values_at_the_right_paths(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    result = registry.dispatch("analyze_portfolio_risk", {"lookback": "3y"})
    engine = run_analysis(
        concentrated_holdings,
        _series(synthetic_service, concentrated_holdings, [], 3),
        benchmark="IDX.DEMO",
        lookback_years=3,
        now=TOOLS_NOW,
    ).result
    out = result.results

    assert_close(
        {
            k: out[k]
            for k in (
                "annualized_volatility",
                "risk_contribution",
                "weight",
                "total_return",
                "annualized_return",
                "max_drawdown",
                "largest_weight",
                "top3_weight",
                "hhi",
                "effective_positions",
            )
        },
        {
            "annualized_volatility": engine.risk.volatility,
            "risk_contribution": engine.risk.risk_contributions,
            "weight": {p.ticker: p.weight for p in engine.valuation.positions},
            "total_return": engine.performance.total_return,
            "annualized_return": engine.performance.annualized_return,
            "max_drawdown": engine.performance.max_drawdown,
            "largest_weight": engine.concentration.largest_weight,
            "top3_weight": engine.concentration.top3_weight,
            "hhi": engine.concentration.hhi,
            "effective_positions": engine.concentration.effective_positions,
        },
    )
    assert out["coverage"] == {
        c.ticker: {
            "candidate_returns": c.candidate_returns,
            "valid_returns": c.valid_returns,
            "missing_returns": c.missing_returns,
        }
        for c in engine.coverage
    }
    assert result.context.risk_window.observations == out["coverage"]["EVCO.DEMO"]["valid_returns"]


def test_the_most_correlated_pairs_are_ranked_highest_first_and_capped_at_three(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    result = registry.dispatch("analyze_portfolio_risk", {"lookback": "3y"})
    engine = run_analysis(
        concentrated_holdings,
        _series(synthetic_service, concentrated_holdings, [], 3),
        benchmark="IDX.DEMO",
        lookback_years=3,
        now=TOOLS_NOW,
    ).result

    pairs = result.results["top_correlated_pairs"]
    assert len(pairs) == 3  # five holdings have ten pairs
    values = list(pairs.values())
    assert values == sorted(values, reverse=True)
    every = sorted(
        engine.risk.correlations[a][b]
        for a in engine.risk.correlations
        for b in engine.risk.correlations
        if a < b
    )
    assert_close(values, every[::-1][:3])
    for key, value in pairs.items():
        a, b = key.split("/")
        assert_close(value, engine.risk.correlations[a][b])
        assert result.fields[f"top_correlated_pairs.{key}"].metric == f"correlation.{key}"


def test_benchmark_figures_are_the_engines_values_for_both_sides(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    result = registry.dispatch("compare_with_benchmark", {"lookback": "1y"})
    engine = run_comparison(
        concentrated_holdings,
        _series(synthetic_service, concentrated_holdings, [], 1),
        benchmark="IDX.DEMO",
        lookback_years=1,
        now=TOOLS_NOW,
    ).result
    out = result.results

    assert_close(
        [
            out["portfolio"]["annualized_volatility"],
            out["benchmark"]["annualized_volatility"],
            out["portfolio"]["total_return"],
            out["benchmark"]["total_return"],
            out["portfolio"]["max_drawdown"],
            out["beta"],
            out["correlation"],
        ],
        [
            engine.portfolio_volatility,
            engine.benchmark_volatility,
            engine.portfolio_performance.total_return,
            engine.benchmark_performance.total_return,
            engine.portfolio_performance.max_drawdown,
            engine.beta,
            engine.correlation,
        ],
    )
    assert result.context.benchmark == "IDX.DEMO"
    # The two sides are different quantities, so they have different metric names.
    assert result.fields["portfolio.total_return"].metric == "total_return"
    assert result.fields["benchmark.total_return"].metric == "benchmark_total_return"


def test_a_custom_benchmark_is_used_and_validated(synthetic_service, concentrated_holdings):
    registry = make_registry(concentrated_holdings, synthetic_service)

    held = registry.dispatch("compare_with_benchmark", {"benchmark": "bank.demo", "lookback": "1y"})
    outside = registry.dispatch(
        "compare_with_benchmark", {"benchmark": "UTIL.DEMO", "lookback": "1y"}
    )

    assert held.ok and held.context.benchmark == "BANK.DEMO"
    assert outside.ok and outside.context.benchmark == "UTIL.DEMO"
    assert "UTIL.DEMO" in {d.ticker for d in outside.context.data_version}
    assert held.results["benchmark"]["total_return"] != outside.results["benchmark"]["total_return"]


def test_simulation_figures_are_the_engines_values_on_both_sides(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    args = {"trades": [{"sell_ticker": "EVCO.DEMO", "dollars": 5000, "buy_ticker": "UTIL.DEMO"}]}
    result = registry.dispatch("simulate_reallocation", args)
    from copilot.domain import Trade

    engine = run_reallocation(
        concentrated_holdings,
        [Trade(sell_ticker="EVCO.DEMO", dollars="5000", buy_ticker="UTIL.DEMO")],
        _series(synthetic_service, concentrated_holdings, ["UTIL.DEMO"], 3),
        benchmark="IDX.DEMO",
        lookback_years=3,
        now=TOOLS_NOW,
    ).result
    out = result.results

    assert result.ok
    assert_close(
        [
            out["before"]["annualized_volatility"],
            out["after"]["annualized_volatility"],
            out["before"]["risk_contribution"],
            out["after"]["risk_contribution"],
            out["after"]["max_drawdown"],
            out["after"]["effective_positions"],
        ],
        [
            engine.before.risk.volatility,
            engine.after.risk.volatility,
            engine.before.risk.risk_contributions,
            engine.after.risk.risk_contributions,
            engine.after.performance.max_drawdown,
            engine.after.concentration.effective_positions,
        ],
    )
    assert_close(out["trades"][0]["proceeds"], 5000.0, HAND)  # dollars requested
    assert set(out["after"]["weight"]) == {
        "EVCO.DEMO",
        "IDX.DEMO",
        "BANK.DEMO",
        "SOFT.DEMO",
        "BOND.DEMO",
        "UTIL.DEMO",
    }


def test_two_trades_are_reported_in_order_with_their_own_metadata(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    args = {
        "trades": [
            {"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "UTIL.DEMO"},
            {"sell_ticker": "BOND.DEMO", "shares": 5, "buy_ticker": "UTIL.DEMO"},
        ]
    }

    result = registry.dispatch("simulate_reallocation", args)

    assert result.ok
    assert [t["sell_ticker"] for t in result.results["trades"]] == ["EVCO.DEMO", "BOND.DEMO"]
    assert_close(result.results["trades"][1]["shares_sold"], 5.0, HAND)
    assert result.fields["trades.1.proceeds"] == FieldMeta(
        "trade.1.proceeds", "usd", "realloc:1", "valuation"
    )
    assert result.scenarios.keys() == {"current", "realloc:1"}  # one scenario, two trades


# --- field metadata -------------------------------------------------------------------------------


class _GapProvider:
    """Synthetic prices, with SOFT.DEMO missing one session 30 sessions before the end, so the
    continuous performance run is shorter than 60 sessions while the risk window survives."""

    def __init__(self):
        self.inner = SyntheticProvider()

    def get_series(self, ticker, start, end):
        series = self.inner.get_series(ticker, start, end)
        if ticker != "SOFT.DEMO":
            return series
        frame = series.to_frame()
        if len(frame) < 60:  # a short fetch (the summary's) does not reach the gap
            return series
        frame = frame.drop(frame.index[-30])
        return PriceSeries(ticker=ticker, source=series.source, data=frame)


def _scenarios():
    synthetic = make_service(SyntheticProvider())
    holdings = [
        Holding(ticker="EVCO.DEMO", shares="200"),
        Holding(ticker="IDX.DEMO", shares="30"),
        Holding(ticker="BANK.DEMO", shares="20"),
        Holding(ticker="SOFT.DEMO", shares="10"),
        Holding(ticker="BOND.DEMO", shares="15"),
    ]
    return {
        "synthetic": make_registry(holdings, synthetic),
        "flat": _flat_registry(),
        "gap": make_registry(holdings, make_service(_GapProvider())),
    }


ALL_CALLS = [
    ("get_portfolio_summary", {}),
    ("analyze_portfolio_risk", {"lookback": "1y"}),
    ("analyze_portfolio_risk", {"lookback": "5y"}),
    ("compare_with_benchmark", {"lookback": "3y"}),
    ("compare_with_benchmark", {"benchmark": "UTIL.DEMO", "lookback": "1y"}),
    ("simulate_reallocation", HALF_EVCO_TO_IDX),
    (
        "simulate_reallocation",
        {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 1, "buy_ticker": "BOND.DEMO"}]},
    ),
    (
        "simulate_reallocation",
        {
            "trades": [
                {"sell_ticker": "EVCO.DEMO", "dollars": 100, "buy_ticker": "UTIL.DEMO"},
                {"sell_ticker": "UTIL.DEMO", "fraction": 0.5, "buy_ticker": "BANK.DEMO"},
            ]
        },
    ),
]


FLAT_CALLS = [
    ("get_portfolio_summary", {}),
    ("analyze_portfolio_risk", {"lookback": "1y"}),
    ("compare_with_benchmark", {"lookback": "3y"}),
    ("simulate_reallocation", HALF_EVCO_TO_IDX),
]
CASES = [
    *(("synthetic", n, a) for n, a in ALL_CALLS),
    *(("gap", n, a) for n, a in ALL_CALLS),
    *(("flat", n, a) for n, a in FLAT_CALLS),
]


@pytest.mark.parametrize(("scenario", "name", "args"), CASES)
def test_every_numeric_field_has_metadata_and_every_metadata_entry_has_a_field(
    scenario, name, args
):
    result = _scenarios()[scenario].dispatch(name, args)

    assert result.ok, result.error
    numeric = set(iter_numeric_paths(result.results))
    assert numeric, "a successful result has figures"
    assert numeric == set(result.fields)
    for path, meta in result.fields.items():
        assert meta.scenario_id in result.scenarios, path
        assert meta.metric and meta.unit and meta.window_kind


def _segments(node, prefix=()):
    if isinstance(node, dict):
        for key, child in node.items():
            yield from _segments(child, (*prefix, key))
    elif isinstance(node, list):
        for i, child in enumerate(node):
            yield from _segments(child, (*prefix, i))
    elif isinstance(node, int | float) and not isinstance(node, bool):
        yield prefix


_PER_TICKER = {"weight", "risk_contribution", "shares", "price", "value"}
_RISK_NAMES = {"annualized_volatility", "beta", "correlation"}
_PERFORMANCE_NAMES = {"total_return", "annualized_return", "max_drawdown"}


def _expected(segments):
    """The metric and window kind the naming rules give a figure, written out independently."""
    segments = list(segments)
    if segments[0] in ("before", "after"):
        segments = segments[1:]
    head = segments[0]
    if head in _PER_TICKER and len(segments) == 2:
        kind = "risk" if head == "risk_contribution" else "valuation"
        return f"{head}.{segments[1]}", kind
    if head == "coverage":
        return f"{segments[2]}.{segments[1]}", "risk"
    if head == "top_correlated_pairs":
        return f"correlation.{segments[1]}", "risk"
    if head == "trades":
        return f"trade.{segments[1]}.{segments[2]}", "valuation"
    if head in ("portfolio", "benchmark"):
        name = segments[1]
        metric = name if head == "portfolio" else f"benchmark_{name}"
        return metric, "risk" if name in _RISK_NAMES else "performance"
    assert len(segments) == 1, segments
    kind = (
        "risk"
        if head in _RISK_NAMES
        else "performance"
        if head in _PERFORMANCE_NAMES
        else "valuation"
    )
    return head, kind


@pytest.mark.parametrize(("scenario", "name", "args"), CASES)
def test_metrics_and_window_kinds_follow_the_naming_rules(scenario, name, args):
    result = _scenarios()[scenario].dispatch(name, args)
    assert result.ok

    for segments in _segments(result.results):
        path = ".".join(str(s) for s in segments)
        metric, kind = _expected(segments)
        assert (result.fields[path].metric, result.fields[path].window_kind) == (metric, kind), path


def test_scenarios_differ_between_the_sides_of_a_simulation_and_nothing_else():
    result = _scenarios()["synthetic"].dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)
    fields = result.fields
    after_paths = {p for p in fields if p.startswith("after.")}

    for path in after_paths:
        twin = "before." + path.removeprefix("after.")
        if twin not in fields:
            continue  # a ticker bought only on one side
        assert fields[path].metric == fields[twin].metric
        assert fields[path].window_kind == fields[twin].window_kind
        assert fields[path].unit == fields[twin].unit
        assert (fields[twin].scenario_id, fields[path].scenario_id) == ("current", "realloc:1")
    for path in ("annualized_volatility", "max_drawdown", "effective_positions"):
        assert f"before.{path}" in fields and f"after.{path}" in fields
    assert {m.scenario_id for p, m in fields.items() if p.startswith("trades.")} == {"realloc:1"}


def test_a_risk_contribution_is_labelled_by_its_ticker_so_a_swap_changes_the_metric(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    fields = registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"}).fields

    assert fields["risk_contribution.EVCO.DEMO"].metric == "risk_contribution.EVCO.DEMO"
    assert fields["risk_contribution.BOND.DEMO"].metric == "risk_contribution.BOND.DEMO"
    assert fields["weight.EVCO.DEMO"].metric == "weight.EVCO.DEMO"
    assert fields["risk_contribution.EVCO.DEMO"].unit == "pct"


PERFORMANCE_NAMES = ("total_return", "annualized_return", "max_drawdown")


def test_an_unavailable_performance_window_gives_null_metrics_with_its_warning():
    result = _scenarios()["gap"].dispatch("analyze_portfolio_risk", {"lookback": "1y"})

    assert result.ok
    for name in PERFORMANCE_NAMES:
        assert name in result.results and result.results[name] is None  # null, not omitted
        assert name not in result.fields  # a null is not a figure
    assert "performance_available" not in result.results
    assert result.context.performance_window is None
    assert result.context.risk_window is not None
    assert "PERFORMANCE_UNAVAILABLE" in {w.code for w in result.warnings}
    assert isinstance(result.results["annualized_volatility"], float)  # risk is still reported


def test_unavailable_performance_is_null_on_every_side_of_a_comparison_and_a_simulation():
    registry = _scenarios()["gap"]

    comparison = registry.dispatch("compare_with_benchmark", {"lookback": "1y"})
    simulation = registry.dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    for side in ("portfolio", "benchmark"):
        for name in PERFORMANCE_NAMES:
            assert comparison.results[side][name] is None
    for side in ("before", "after"):
        for name in PERFORMANCE_NAMES:
            assert simulation.results[side][name] is None
    for result in (comparison, simulation):
        assert "PERFORMANCE_UNAVAILABLE" in {w.code for w in result.warnings}
        assert isinstance(
            result.results.get("before", result.results.get("portfolio"))["annualized_volatility"],
            float,
        )


def test_zero_variance_gives_null_risk_contributions_beta_and_correlation():
    registry = _flat_registry()

    analysis = registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"})
    comparison = registry.dispatch("compare_with_benchmark", {"lookback": "1y"})
    simulation = registry.dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    assert analysis.results["risk_contribution"] == {"EVCO.DEMO": None, "BOND.DEMO": None}
    assert "ZERO_VARIANCE" in {w.code for w in analysis.warnings}
    assert "beta" in comparison.results and comparison.results["beta"] is None
    assert "correlation" in comparison.results and comparison.results["correlation"] is None
    assert "BENCHMARK_ZERO_VARIANCE" in {w.code for w in comparison.warnings}
    assert simulation.results["before"]["risk_contribution"] == {
        "EVCO.DEMO": None,
        "BOND.DEMO": None,
    }
    assert simulation.results["after"]["risk_contribution"] == {
        "EVCO.DEMO": None,
        "BOND.DEMO": None,
        "IDX.DEMO": None,
    }
    assert_close(analysis.results["annualized_volatility"], 0.0, HAND)  # volatility is 0, not null


_EXPLAINED_BY = {
    "risk_contribution": {"ZERO_VARIANCE"},
    "beta": {"BENCHMARK_ZERO_VARIANCE", "ZERO_VARIANCE"},
    "correlation": {"BENCHMARK_ZERO_VARIANCE", "ZERO_VARIANCE"},
    **dict.fromkeys(PERFORMANCE_NAMES, {"PERFORMANCE_UNAVAILABLE"}),
}


@pytest.mark.parametrize(("scenario", "name", "args"), CASES)
def test_a_null_has_no_metadata_and_a_warning_that_explains_it(scenario, name, args):
    result = _scenarios()[scenario].dispatch(name, args)
    assert result.ok

    codes = {w.code for w in result.warnings}
    for path in iter_null_paths(result.results):
        assert path not in result.fields, path
        kind = next(k for k in _EXPLAINED_BY if k in path.split(".") or path.endswith(f".{k}"))
        assert _EXPLAINED_BY[kind] & codes, (path, codes)


def test_the_envelope_has_exactly_the_planned_fields_and_is_json_clean():
    result = _scenarios()["synthetic"].dispatch("simulate_reallocation", HALF_EVCO_TO_IDX)

    as_dict = result.to_dict()

    assert set(as_dict) == {
        "ok",
        "base_portfolio_hash",
        "context",
        "scenarios",
        "results",
        "fields",
        "warnings",
        "error",
    }
    assert set(as_dict["context"]) == {
        "context_id",
        "valuation_session",
        "performance_window",
        "risk_window",
        "benchmark",
        "data_version",
        "assumptions",
    }
    assert set(next(iter(as_dict["fields"].values()))) == {
        "metric",
        "unit",
        "scenario_id",
        "window_kind",
    }
    assert as_dict["ok"] is True and as_dict["error"] is None
    assert_close(json.loads(json.dumps(as_dict)), as_dict)


def test_repeating_a_call_gives_the_same_figures_and_ids():
    registry = _scenarios()["synthetic"]

    first = registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"})
    second = registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"})

    assert_close(first.results, second.results)
    assert first.context.context_id == second.context.context_id
    assert first.base_portfolio_hash == second.base_portfolio_hash


# --- the null contract, spelled out per unavailable value ----------------------------------------
# Each case names every path that must be null, and the warning code that must stay in the envelope.

_PERF = ("total_return", "annualized_return", "max_drawdown")


def _paths(*groups):
    return {f"{prefix}{name}" for prefix, names in groups for name in names}


NULL_CONTRACT = [
    pytest.param(
        "gap",
        "analyze_portfolio_risk",
        {"lookback": "1y"},
        _paths(("", _PERF)),
        "PERFORMANCE_UNAVAILABLE",
        id="analysis-performance",
    ),
    pytest.param(
        "gap",
        "compare_with_benchmark",
        {"lookback": "1y"},
        _paths(("portfolio.", _PERF), ("benchmark.", _PERF)),
        "PERFORMANCE_UNAVAILABLE",
        id="comparison-performance",
    ),
    pytest.param(
        "gap",
        "simulate_reallocation",
        HALF_EVCO_TO_IDX,
        _paths(("before.", _PERF), ("after.", _PERF)),
        "PERFORMANCE_UNAVAILABLE",
        id="simulation-performance",
    ),
    pytest.param(
        "flat",
        "analyze_portfolio_risk",
        {"lookback": "1y"},
        {"risk_contribution.EVCO.DEMO", "risk_contribution.BOND.DEMO"},
        "ZERO_VARIANCE",
        id="analysis-risk-contribution",
    ),
    pytest.param(
        "flat",
        "compare_with_benchmark",
        {"lookback": "1y"},
        {"beta", "correlation"},
        "BENCHMARK_ZERO_VARIANCE",
        id="comparison-beta-correlation",
    ),
    pytest.param(
        "flat",
        "simulate_reallocation",
        HALF_EVCO_TO_IDX,
        {
            "before.risk_contribution.EVCO.DEMO",
            "before.risk_contribution.BOND.DEMO",
            "after.risk_contribution.EVCO.DEMO",
            "after.risk_contribution.BOND.DEMO",
            "after.risk_contribution.IDX.DEMO",
        },
        "ZERO_VARIANCE",
        id="simulation-risk-contribution",
    ),
]


@pytest.mark.parametrize(("scenario", "name", "args", "expected_nulls", "code"), NULL_CONTRACT)
def test_unavailable_keys_stay_present_as_null_without_metadata_and_keep_their_warning(
    scenario, name, args, expected_nulls, code
):
    result = _scenarios()[scenario].dispatch(name, args)
    assert result.ok, result.error

    # Present as null: exactly these keys, no more, and still null after JSON.
    assert set(iter_null_paths(result.results)) == expected_nulls
    as_dict = result.to_dict()
    assert set(iter_null_paths(json.loads(json.dumps(as_dict["results"])))) == expected_nulls

    # No metadata, in the envelope object or its JSON form; the numeric leaves are the only
    # entries, so a null cannot be mistaken for a citable figure.
    assert not expected_nulls & set(result.fields)
    assert not expected_nulls & set(as_dict["fields"])
    assert set(result.fields) == set(iter_numeric_paths(result.results))

    # The warning that explains the null survives into the envelope and its JSON form.
    assert code in {w.code for w in result.warnings}
    explaining = [w for w in as_dict["warnings"] if w["code"] == code]
    assert explaining and all(w["message"] for w in explaining)
