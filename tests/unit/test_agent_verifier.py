"""Hard verifier checks (PLAN section 7): an adversarial suite on hand-built results, no LLM."""

import pytest
from agent_support import (
    BASE,
    OTHER_BASE,
    analysis_result,
    answer,
    change,
    make_context,
    make_result,
    reallocation_result,
    ref,
    value,
    vol_change,
)

from copilot.agent.statements import parse_answer
from copilot.agent.verifier import (
    CONTEXT_MISMATCH,
    DUPLICATE_STATEMENT_ID,
    FAILED_TOOL_CALL,
    FIGURE_IN_PROSE,
    INVALID_SCHEMA,
    METRIC_MISMATCH,
    MISSING_WINDOW,
    MIXED_TOOL_CALLS,
    NOT_A_FIGURE,
    NULL_FIELD,
    SAME_SCENARIO,
    SCENARIO_MISMATCH,
    STALE_RESULT,
    UNIT_MISMATCH,
    UNKNOWN_FIELD,
    UNKNOWN_LABEL,
    UNKNOWN_METRIC,
    UNKNOWN_SCENARIO,
    UNKNOWN_TOOL_CALL,
    UNREFERENCED_STATEMENT,
    WINDOW_KIND_MISMATCH,
    figures_in_prose,
    verify,
)
from copilot.engine.analysis import CURRENT
from copilot.tools.envelope import ScenarioInfo, ToolResult

AFTER_WEIGHT = value("S2", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "realloc:1")


def _results(**extra):
    return {"t1": reallocation_result(), **extra}


def _codes(raw, results=None, current=BASE):
    report = verify(raw, _results() if results is None else results, current)
    return set(report.codes), report


# --- accepted answers -----------------------------------------------------------------------------


def test_valid_value_and_change_statements_are_accepted():
    report = verify(answer(vol_change(), AFTER_WEIGHT), _results(), BASE)
    assert report.ok and report.errors == ()
    assert [s.id for s in report.answer.statements] == ["S1", "S2"]


def test_a_what_if_scenario_with_matching_base_hash_is_accepted():
    # realloc:1's scenario hash differs from the base hash by design; freshness is the base hash
    result = reallocation_result()
    assert result.scenarios["realloc:1"].scenario_hash != result.base_portfolio_hash
    report = verify(answer(AFTER_WEIGHT | {"id": "S1"}), {"t1": result}, BASE)
    assert report.ok


def test_a_reversed_change_within_one_call_is_accepted():
    statement = change(
        "S1",
        "annualized_volatility",
        ref("t1", "after.annualized_volatility", "realloc:1"),
        ref("t1", "before.annualized_volatility", CURRENT),
    )
    assert verify(answer(statement), _results(), BASE).ok


def test_an_answer_with_no_statements_is_accepted():
    raw = {"statements": [], "explanation": "Which holding would you like to sell, and how much?"}
    assert verify(raw, {}, BASE).ok


def test_a_parsed_answer_is_accepted_as_input():
    assert verify(parse_answer(answer(vol_change())), _results(), BASE).ok


# --- references -----------------------------------------------------------------------------------


def test_a_swapped_metric_is_rejected():
    statement = value("S1", "annualized_volatility", "t1", "before.max_drawdown", CURRENT)
    codes, report = _codes(answer(statement))
    assert codes == {METRIC_MISMATCH}
    assert report.errors[0].statement_id == "S1" and report.errors[0].message.startswith("S1: ")


def test_a_swapped_ticker_is_a_swapped_metric():
    result = make_result(
        [
            (("weight", "EVCO.DEMO"), 0.4, "weight.EVCO.DEMO", "pct", CURRENT, "valuation"),
            (("weight", "IDX.DEMO"), 0.6, "weight.IDX.DEMO", "pct", CURRENT, "valuation"),
        ]
    )
    statement = value("S1", "weight.EVCO.DEMO", "t1", "weight.IDX.DEMO", CURRENT)
    assert _codes(answer(statement), {"t1": result})[0] == {METRIC_MISMATCH}


def test_a_wrong_scenario_is_rejected():
    statement = value("S1", "annualized_volatility", "t1", "after.annualized_volatility", CURRENT)
    assert _codes(answer(statement))[0] == {SCENARIO_MISMATCH}


def test_a_follow_up_cannot_cite_a_new_scenario_under_the_old_id():
    statement = value(
        "S1", "annualized_volatility", "t2", "after.annualized_volatility", "realloc:1"
    )
    results = {"t1": reallocation_result(), "t2": reallocation_result(number=2)}
    assert _codes(answer(statement), results)[0] == {SCENARIO_MISMATCH}


def test_a_missing_field_is_rejected():
    statement = value("S1", "annualized_volatility", "t1", "after.volatility", "realloc:1")
    assert _codes(answer(statement))[0] == {UNKNOWN_FIELD}


def test_a_null_field_cannot_be_cited():
    statement = value("S1", "total_return", "t1", "after.total_return", "realloc:1")
    codes, report = _codes(answer(statement))
    assert codes == {NULL_FIELD}
    assert "unavailable" in report.errors[0].message


def test_an_unknown_tool_call_is_rejected():
    statement = value("S1", "annualized_volatility", "t9", "annualized_volatility", CURRENT)
    assert _codes(answer(statement))[0] == {UNKNOWN_TOOL_CALL}


def test_a_failed_tool_call_cannot_be_cited():
    results = {"t1": ToolResult.failure("NOT_HELD", "TSLA is not held.")}
    statement = value("S1", "annualized_volatility", "t1", "after.annualized_volatility", "x")
    assert _codes(answer(statement), results)[0] == {FAILED_TOOL_CALL}


def test_a_field_whose_value_is_not_a_finite_number_is_rejected():
    result = analysis_result()
    result.results["annualized_volatility"] = float("nan")  # metadata kept, value corrupted
    statement = value("S1", "annualized_volatility", "t1", "annualized_volatility", CURRENT)
    assert _codes(answer(statement), {"t1": result})[0] == {NOT_A_FIGURE}


def test_a_scenario_the_result_does_not_describe_is_rejected():
    result = make_result(
        [(("x",), 0.1, "annualized_volatility", "pct", "realloc:7", "risk")],
        scenarios={CURRENT: ScenarioInfo(BASE, "Current saved holdings")},
    )
    statement = value("S1", "annualized_volatility", "t1", "x", "realloc:7")
    assert _codes(answer(statement), {"t1": result})[0] == {UNKNOWN_SCENARIO}


def test_a_field_without_its_window_is_rejected():
    result = make_result(
        [(("max_drawdown",), -0.25, "max_drawdown", "pct", CURRENT, "performance")],
        context=make_context(performance=None),
    )
    statement = value("S1", "max_drawdown", "t1", "max_drawdown", CURRENT)
    assert _codes(answer(statement), {"t1": result})[0] == {MISSING_WINDOW}


def test_a_metric_without_a_display_name_is_rejected():
    result = make_result([(("odd",), 0.1, "mystery_metric", "pct", CURRENT, "risk")])
    statement = value("S1", "mystery_metric", "t1", "odd", CURRENT)
    assert _codes(answer(statement), {"t1": result})[0] == {UNKNOWN_METRIC}


# --- freshness ------------------------------------------------------------------------------------


def test_a_stale_base_hash_is_rejected():
    codes, report = _codes(answer(vol_change()), current=OTHER_BASE)
    assert codes == {STALE_RESULT}
    assert "run the tools again" in report.errors[0].message


def test_a_stale_result_that_is_not_cited_does_not_matter():
    results = {"t1": reallocation_result(), "t0": analysis_result(base=OTHER_BASE)}
    assert verify(answer(vol_change()), results, BASE).ok


def test_a_fresh_rerun_is_accepted_after_an_edit():
    results = {"t0": analysis_result(base=OTHER_BASE), "t1": analysis_result(base=BASE)}
    stale = value("S1", "annualized_volatility", "t0", "annualized_volatility", CURRENT)
    fresh = value("S1", "annualized_volatility", "t1", "annualized_volatility", CURRENT)
    assert _codes(answer(stale), results)[0] == {STALE_RESULT}
    assert verify(answer(fresh), results, BASE).ok


# --- change statements ----------------------------------------------------------------------------


def _cross_call(results):
    statement = change(
        "S1",
        "annualized_volatility",
        ref("t1", "before.annualized_volatility", CURRENT),
        ref("t2", "after.annualized_volatility", "realloc:1"),
    )
    return _codes(answer(statement), results)[0]


def test_a_cross_call_change_is_rejected_even_when_contexts_match():
    results = {"t1": reallocation_result(), "t2": reallocation_result()}
    assert results["t1"].context.context_id == results["t2"].context.context_id
    assert _cross_call(results) == {MIXED_TOOL_CALLS}


def test_a_cross_call_change_with_different_contexts_is_rejected():
    # same metric and window kind on both sides; only the tool call and its context differ
    results = {
        "t1": reallocation_result(),
        "t2": reallocation_result(context=make_context(fetch_id="f2")),
    }
    assert results["t1"].context.context_id != results["t2"].context.context_id
    assert _cross_call(results) == {MIXED_TOOL_CALLS, CONTEXT_MISMATCH}


def test_a_change_with_one_side_of_another_metric_is_rejected():
    # same unit and window kind (pct, risk); only the metric differs
    statement = change(
        "S1",
        "annualized_volatility",
        ref("t1", "before.risk_contribution.EVCO.DEMO", CURRENT),
        ref("t1", "after.annualized_volatility", "realloc:1"),
    )
    assert _codes(answer(statement))[0] == {METRIC_MISMATCH}


def test_a_change_within_one_scenario_is_rejected():
    statement = change(
        "S1",
        "annualized_volatility",
        ref("t1", "before.annualized_volatility", CURRENT),
        ref("t1", "before.annualized_volatility", CURRENT),
    )
    assert _codes(answer(statement))[0] == {SAME_SCENARIO}


def _mismatched(unit, kind):
    result = make_result(
        [
            (("before", "m"), 0.3, "annualized_volatility", "pct", CURRENT, "risk"),
            (("after", "m"), 0.2, "annualized_volatility", unit, "realloc:1", kind),
        ],
        scenarios={
            CURRENT: ScenarioInfo(BASE, "Current saved holdings"),
            "realloc:1": ScenarioInfo("c" * 64, "Hypothetical reallocation"),
        },
    )
    statement = change(
        "S1",
        "annualized_volatility",
        ref("t1", "before.m", CURRENT),
        ref("t1", "after.m", "realloc:1"),
    )
    return _codes(answer(statement), {"t1": result})[0]


def test_a_change_with_mismatched_window_kinds_is_rejected():
    assert _mismatched("pct", "performance") == {WINDOW_KIND_MISMATCH}


def test_a_change_with_mismatched_units_is_rejected():
    assert _mismatched("ratio", "risk") == {UNIT_MISMATCH}


# --- labels ---------------------------------------------------------------------------------------


def test_an_unknown_label_is_rejected():
    raw = answer(vol_change(), explanation="Volatility falls [S1], see also [S9].")
    codes, report = _codes(raw)
    assert codes == {UNKNOWN_LABEL}
    assert report.errors[0].statement_id == "S9"


def test_an_unreferenced_statement_is_rejected():
    raw = answer(vol_change(), AFTER_WEIGHT, explanation="Volatility falls [S1].")
    codes, report = _codes(raw)
    assert codes == {UNREFERENCED_STATEMENT}
    assert report.errors[0].statement_id == "S2"


def test_duplicate_statement_ids_are_rejected():
    raw = answer(vol_change(), AFTER_WEIGHT | {"id": "S1"}, explanation="[S1]")
    assert _codes(raw)[0] == {DUPLICATE_STATEMENT_ID}


def test_a_malformed_answer_is_a_schema_error_and_nothing_else():
    codes, report = _codes({"statements": [vol_change() | {"value": 0.248}], "explanation": "x"})
    assert codes == {INVALID_SCHEMA} and report.answer is None
    assert "value" in report.errors[0].message


def test_every_failure_is_reported_at_once():
    raw = answer(
        value("S1", "annualized_volatility", "t1", "before.max_drawdown", CURRENT),
        explanation="Volatility is 31.2% [S1] [S4].",
    )
    assert _codes(raw)[0] == {METRIC_MISMATCH, UNKNOWN_LABEL, FIGURE_IN_PROSE}


# --- figures in prose -----------------------------------------------------------------------------

BLOCKED = [
    "12%",
    "12 %",
    "12.5%",
    "-6.4%",
    "−6.4%",
    "+3%",
    ".25%",
    "6 percentage points",
    "6 Percentage Points",
    "6 PERCENT",
    "6pp",
    "6 pp",
    "6 p.p.",
    "20 basis points",
    "20bps",
    "20 bp",
    "12 percent",
    "12 per cent",
    "12-percent",
    "12 pct",
    "-6.4 points",
    "3 points",
    "4 pts",
    "$2,500",
    "$ 2,500",
    "-$300",
    "−$300",
    "US$5",
    "USD 300",
    "usd300",
    "2,500 dollars",
    "€100",
    "£100",
    "0.25 vol",
    "volatility of .25",
    "beta of 1.12",
    "1.47 effective positions",
    "+0.9",
]


@pytest.mark.parametrize("figure", BLOCKED)
def test_percent_currency_and_decimal_figures_in_prose_are_rejected(figure):
    raw = answer(vol_change(), explanation=f"Volatility changes by {figure} after the trade [S1].")
    codes, report = _codes(raw)
    assert codes == {FIGURE_IN_PROSE}
    assert figures_in_prose(f"by {figure} after") != []


CURRENCY_SUFFIXES = [
    "100€",
    "100 €",
    "2,500$",
    "2,500 $",
    "50£",
    "300 EUR",
    "300 gbp",
    "300 pounds",
    "300 US dollars",
    "3 million dollars",
    "3k dollars",
    "3m USD",
    "2 billion euros",
    "-300 euros",
]


@pytest.mark.parametrize("figure", CURRENCY_SUFFIXES)
def test_currency_suffixes_in_prose_are_rejected(figure):
    # regression (review of Task 5.2): signs, codes and scale words after the numeral were missed
    raw = answer(vol_change(), explanation=f"The trade moves {figure} into IDX.DEMO [S1].")
    assert _codes(raw)[0] == {FIGURE_IN_PROSE}


@pytest.mark.parametrize("text", ["3 million shares", "100 sessions", "the 2 largest holdings"])
def test_numerals_with_a_scale_but_no_currency_are_allowed(text):
    assert figures_in_prose(f"It covers {text} in all.") == []


ALLOWED = [
    "the S&P 500",
    "the 2020 crash",
    "the 3-year window",
    "half your shares",
    "the top-3 positions",
    "the 2 largest holdings",
    "EVCO.DEMO and IDX.DEMO",
    "the window from 2023-10-02 to 2026-10-20",
    "an S&P 500 ETF. In 2020",
]


@pytest.mark.parametrize("text", ALLOWED)
def test_ordinary_numerals_in_prose_are_allowed(text):
    raw = answer(vol_change(), explanation=f"Compared with {text}, volatility falls [S1].")
    assert verify(raw, _results(), BASE).ok
    assert figures_in_prose(text) == []


@pytest.mark.parametrize("text", ["beta is 2", "ten percent", "twenty basis points"])
def test_the_prose_check_is_bounded_and_does_not_prove_grounding(text):
    # documented limitation: whole numerals without a unit and spelled-out figures pass the hard
    # check; they are matters for the eval-only wording lint, not for verify()
    assert figures_in_prose(text) == []


@pytest.mark.parametrize(
    "text, rephrased",
    [
        ("the 2010 euro crisis", "the euro crisis of 2010"),
        ("3 points to consider", "three points to consider"),
    ],
)
def test_known_false_positives_are_blocked_and_a_rephrasing_passes(text, rephrased):
    # documented limitation: year-shaped numbers are not exempted, since that would let genuine
    # amounts through; the retry rephrases instead
    assert figures_in_prose(text) != []
    assert figures_in_prose(rephrased) == []
