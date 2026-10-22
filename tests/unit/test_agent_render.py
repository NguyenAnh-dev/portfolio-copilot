"""Statement renderer: full text from trusted results, named scenarios, exact display rounding."""

from decimal import ROUND_DOWN, Decimal, localcontext

import pytest
from agent_support import (
    BASE,
    REALLOC_1,
    TAIL_HYPOTHETICAL_VALUATION,
    TAIL_PERFORMANCE,
    TAIL_RISK,
    TAIL_VALUATION,
    analysis_result,
    answer,
    change,
    make_result,
    reallocation_result,
    ref,
    value,
    vol_change,
)
from tools_support import IDENTITY

from copilot.agent.metrics import UnknownMetric, metric_label
from copilot.agent.render import (
    DOWN,
    UNCHANGED,
    UP,
    format_change,
    format_value,
    render_statements,
)
from copilot.agent.statements import parse_answer
from copilot.engine.analysis import CURRENT
from copilot.tools.envelope import ScenarioInfo
from copilot.tools.handlers import CURRENT_LABEL, REALLOCATION_LABEL


def _render(*statements, results=None):
    results = {"t1": reallocation_result()} if results is None else results
    return render_statements(parse_answer(answer(*statements)), results)


def _two_scenarios(before, after, unit="pct", kind="risk", metric="annualized_volatility"):
    return {
        "t1": make_result(
            [
                (("before", "m"), before, metric, unit, CURRENT, kind),
                (("after", "m"), after, metric, unit, "realloc:1", kind),
            ],
            scenarios={
                CURRENT: ScenarioInfo(BASE, CURRENT_LABEL),
                "realloc:1": ScenarioInfo("c" * 64, REALLOCATION_LABEL),
            },
        )
    }


def _m_change(metric="annualized_volatility", reverse=False):
    sides = [ref("t1", "before.m", CURRENT), ref("t1", "after.m", "realloc:1")]
    if reverse:
        sides.reverse()
    return change("S1", metric, *sides)


# --- full text ------------------------------------------------------------------------------------


def test_a_change_statement_renders_metric_scenarios_values_change_and_dates():
    (s,) = _render(vol_change())
    assert s.text == (
        f"Annualized volatility, {REALLOC_1}: 24.8% "
        f"({CURRENT_LABEL}: 31.2%; change: −6.4 percentage points). {TAIL_RISK}"
    )
    assert (s.kind, s.metric, s.unit, s.window_kind) == (
        "change",
        "annualized_volatility",
        "pct",
        "risk",
    )
    assert (s.scenario_id, s.from_scenario_id, s.direction) == ("realloc:1", CURRENT, DOWN)
    assert s.value == pytest.approx(0.248, **IDENTITY)
    assert s.from_value == pytest.approx(0.312, **IDENTITY)
    assert s.change == pytest.approx(0.248 - 0.312, **IDENTITY)
    assert s.tool_call_id == "t1"
    assert s.context_id == reallocation_result().context.context_id


def test_a_reversed_change_swaps_the_labels_and_the_sign():
    reverse = change(
        "S1",
        "annualized_volatility",
        ref("t1", "after.annualized_volatility", "realloc:1"),
        ref("t1", "before.annualized_volatility", CURRENT),
    )
    (forward,), (backward,) = _render(vol_change()), _render(reverse)
    assert backward.text == (
        f"Annualized volatility, {CURRENT_LABEL}: 31.2% "
        f"({REALLOC_1}: 24.8%; change: +6.4 percentage points). {TAIL_RISK}"
    )
    assert (backward.scenario_id, backward.from_scenario_id) == (CURRENT, "realloc:1")
    assert backward.change == pytest.approx(-forward.change, **IDENTITY)
    assert (forward.direction, backward.direction) == (DOWN, UP)


def test_a_current_value_statement_at_the_valuation_session():
    (s,) = _render(
        value("S1", "weight.EVCO.DEMO", "t1", "weight.EVCO.DEMO", CURRENT),
        results={"t1": analysis_result()},
    )
    assert s.text == f"EVCO.DEMO weight, {CURRENT_LABEL}: 40.0%. {TAIL_VALUATION}"
    assert s.change is None and s.direction is None and s.from_value is None


def test_a_hypothetical_value_statement_is_labelled_hypothetical():
    (s,) = _render(value("S1", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "realloc:1"))
    assert s.text == f"EVCO.DEMO weight, {REALLOC_1}: 20.0%. {TAIL_HYPOTHETICAL_VALUATION}"


def test_a_performance_metric_shows_the_performance_window():
    (s,) = _render(
        value("S1", "max_drawdown", "t1", "max_drawdown", CURRENT),
        results={"t1": analysis_result()},
    )
    assert s.text == f"Max drawdown, {CURRENT_LABEL}: −25.0%. {TAIL_PERFORMANCE}"


def test_a_risk_value_statement_shows_the_risk_window():
    (s,) = _render(
        value("S1", "annualized_volatility", "t1", "annualized_volatility", CURRENT),
        results={"t1": analysis_result()},
    )
    assert s.text == f"Annualized volatility, {CURRENT_LABEL}: 31.2%. {TAIL_RISK}"


def test_a_zero_change_has_no_sign_and_is_unchanged():
    (s,) = _render(
        change(
            "S1",
            "total_value",
            ref("t1", "before.total_value", CURRENT),
            ref("t1", "after.total_value", "realloc:1"),
        )
    )
    assert s.text.startswith(
        f"Total value, {REALLOC_1}: $6,250.00 ({CURRENT_LABEL}: $6,250.00; change: $0.00). "
    )
    assert s.direction == UNCHANGED and s.change == pytest.approx(0.0, **IDENTITY)


def test_ratio_and_positions_changes_use_two_decimals():
    (s,) = _render(
        change(
            "S1",
            "effective_positions",
            ref("t1", "before.effective_positions", CURRENT),
            ref("t1", "after.effective_positions", "realloc:1"),
        )
    )
    assert s.text.startswith(
        f"Effective number of positions, {REALLOC_1}: 2.78 ({CURRENT_LABEL}: 1.47; change: +1.31). "
    )


def test_statements_render_in_answer_order():
    rendered = _render(
        value("S2", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "realloc:1"), vol_change()
    )
    assert [s.id for s in rendered] == ["S2", "S1"]


# --- rounding -------------------------------------------------------------------------------------


def test_a_change_is_computed_from_unrounded_values():
    # shown 10.0% and 11.0%, but the change is 0.902 points, not the 1.0 the shown values suggest
    (s,) = _render(_m_change(), results=_two_scenarios(0.10049, 0.10951))
    assert "11.0% (Current saved holdings: 10.0%; change: +0.9 percentage points)" in s.text
    assert s.change == pytest.approx(0.00902, **IDENTITY)


def test_a_change_that_rounds_to_zero_keeps_its_direction():
    (s,) = _render(_m_change(), results=_two_scenarios(0.1004, 0.1006))
    assert "10.1% (Current saved holdings: 10.0%; change: 0.0 percentage points)" in s.text
    assert s.direction == UP


def test_a_reversed_rounding_sensitive_change_reverses_exactly():
    (forward,) = _render(_m_change(), results=_two_scenarios(0.10049, 0.10951))
    (backward,) = _render(_m_change(reverse=True), results=_two_scenarios(0.10049, 0.10951))
    assert "change: −0.9 percentage points" in backward.text
    assert backward.change == pytest.approx(-forward.change, **IDENTITY)


@pytest.mark.parametrize(
    "stored, shown",
    [
        (0.0015, "0.2%"),  # exactly 0.15000000000000000312...%; float 0.0015 * 100 shows 0.1
        (0.0065, "0.6%"),  # exactly 0.64999999999999997...%; float 0.0065 * 100 shows 0.7
        (0.248, "24.8%"),
        (-0.25, "−25.0%"),
        (-0.0004, "0.0%"),  # rounds to zero: no sign
        (0.0, "0.0%"),
    ],
)
def test_percentages_round_the_stored_value_exactly(stored, shown):
    assert format_value(stored, "pct") == shown


@pytest.mark.parametrize(
    "stored, unit, shown",
    [
        (6250.0, "usd", "$6,250.00"),
        (2.125, "usd", "$2.12"),  # 2.125 is exact in binary: half to even
        (-300.5, "usd", "−$300.50"),
        (4.4642857142857, "shares", "4.464286"),
        (200.0, "shares", "200"),
        (1.5, "shares", "1.5"),
        (1.1234, "ratio", "1.12"),
        (-0.456, "ratio", "−0.46"),
        (2.777, "positions", "2.78"),
        (750, "count", "750"),
        (1234, "count", "1,234"),
    ],
)
def test_units_use_the_agreed_precision(stored, unit, shown):
    assert format_value(stored, unit) == shown


@pytest.mark.parametrize(
    "stored, unit, expected",
    [
        # integer-valued floats, so int() gives the exact expected digits independently of Decimal
        (1.2345678901234567e30, "usd", lambda n: f"${n:,}.00"),
        (1.2345678901234567e27, "pct", lambda n: f"{n * 100:,}.0%"),
        (9.87654321987654e25, "ratio", lambda n: f"{n:,}.00"),
        (-1.2345678901234567e30, "usd", lambda n: f"−${-n:,}.00"),
    ],
)
def test_large_values_keep_every_digit_and_their_decimals(stored, unit, expected):
    # regression (review of Task 5.2): abs() rounded to the 28-digit thread context
    assert format_value(stored, unit) == expected(int(stored))


def test_a_large_change_keeps_every_digit():
    big = 1.2345678901234567e30
    # built from the int: a Decimal subtraction here would round to the 28-digit default context
    exact = Decimal(int(big) - 1)
    assert format_change(exact, "usd") == f"+${int(big) - 1:,}.00"


def test_formatting_ignores_the_callers_decimal_context():
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_DOWN
        assert format_value(1234.5, "usd") == "$1,234.50"
        assert format_value(0.0065, "pct") == "0.6%"
        assert format_change(Decimal("-1234.5"), "usd") == "−$1,234.50"


@pytest.mark.parametrize(
    "exact, unit, shown",
    [
        (Decimal("-0.064"), "pct", "−6.4 percentage points"),
        (Decimal("0.00049"), "pct", "0.0 percentage points"),
        (Decimal("12"), "usd", "+$12.00"),
        (Decimal("-0.005"), "usd", "$0.00"),  # half to even: -0.00, shown without a sign
        (Decimal("3"), "count", "+3"),
    ],
)
def test_changes_are_signed_unless_they_round_to_zero(exact, unit, shown):
    assert format_change(exact, unit) == shown


# --- labels from trusted metadata -----------------------------------------------------------------


def test_scenario_labels_come_from_the_result():
    result = reallocation_result(number=2)
    result.scenarios["realloc:2"] = ScenarioInfo("c" * 64, "Relabelled by the tool layer")
    (s,) = _render(vol_change(number=2), results={"t1": result})
    assert "Relabelled by the tool layer (realloc:2): 24.8%" in s.text


@pytest.mark.parametrize(
    "metric, label",
    [
        ("beta", "Beta versus SPY"),
        ("correlation", "Correlation with SPY"),
        ("benchmark_annualized_volatility", "SPY benchmark annualized volatility"),
        ("benchmark_max_drawdown", "SPY benchmark max drawdown"),
        ("risk_contribution.TSLA", "TSLA risk contribution"),
        ("correlation.TSLA/BRK.B", "Correlation of TSLA and BRK.B"),
        ("valid_returns.TSLA", "TSLA valid daily returns"),
        ("hhi", "Position concentration (HHI)"),
        ("top3_weight", "Top-3 positions' combined weight"),
        ("trade.0.proceeds", "Trade 1 proceeds (sell TSLA, buy SPY)"),
        ("trade.1.shares_bought", "Trade 2 shares bought"),
    ],
)
def test_metric_labels(metric, label):
    results = {"trades": [{"sell_ticker": "TSLA", "buy_ticker": "SPY"}]}
    assert metric_label(metric, benchmark="SPY", results=results) == label


@pytest.mark.parametrize(
    "metric",
    [
        "volatility",
        "weight",
        "weight.",
        "weight.tsla",
        "trade.x.proceeds",
        "trade.0.fees",
        "beta.X",
    ],
)
def test_unknown_metrics_have_no_label(metric):
    with pytest.raises(UnknownMetric):
        metric_label(metric, benchmark="SPY", results={})


# --- refusal --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        value("S1", "annualized_volatility", "t1", "before.max_drawdown", CURRENT),
        value("S1", "total_return", "t1", "after.total_return", "realloc:1"),
        change(
            "S1",
            "annualized_volatility",
            ref("t1", "before.annualized_volatility", CURRENT),
            ref("t2", "after.annualized_volatility", "realloc:1"),
        ),
    ],
    ids=["swapped-metric", "null-field", "cross-call"],
)
def test_the_renderer_refuses_a_statement_that_fails_the_checks(statement):
    results = {"t1": reallocation_result(), "t2": reallocation_result()}
    with pytest.raises(ValueError, match="cannot render S1"):
        _render(statement, results=results)
