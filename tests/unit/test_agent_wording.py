"""Eval-only wording lint: flags likely wording problems and never blocks an answer."""

import pytest
from agent_support import (
    BASE,
    analysis_result,
    answer,
    change,
    reallocation_result,
    ref,
    value,
    vol_change,
)

from copilot.agent.render import render_statements
from copilot.agent.statements import parse_answer
from copilot.agent.verifier import verify
from copilot.agent.wording import (
    CONTRADICTING_DIRECTION,
    METRIC_WORD_MISMATCH,
    UNSUPPORTED_CLAIM,
    lint_wording,
)
from copilot.engine.analysis import CURRENT

RC_CHANGE = change(
    "S2",
    "risk_contribution.EVCO.DEMO",
    ref("t1", "before.risk_contribution.EVCO.DEMO", CURRENT),
    ref("t1", "after.risk_contribution.EVCO.DEMO", "realloc:1"),
)
DD_CHANGE = change(
    "S3",
    "max_drawdown",
    ref("t1", "before.max_drawdown", CURRENT),
    ref("t1", "after.max_drawdown", "realloc:1"),
)
VALUE_CHANGE = change(
    "S4",
    "total_value",
    ref("t1", "before.total_value", CURRENT),
    ref("t1", "after.total_value", "realloc:1"),
)
WEIGHT = value("S5", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "realloc:1")


def _lint(explanation, *statements, result=None):
    raw = answer(*statements, explanation=explanation)
    results = {"t1": result or reallocation_result()}
    rendered = render_statements(parse_answer(raw), results)
    return lint_wording(explanation, rendered)


def _codes(flags):
    return [f.code for f in flags]


def test_the_plans_example_explanation_is_clean():
    # volatility 31.2% -> 24.8% and EVCO.DEMO's risk contribution 0.7 -> 0.45: both fall
    text = (
        "Moving half of the EVCO.DEMO position into IDX.DEMO lowers volatility [S1], mainly "
        "because EVCO.DEMO's risk contribution shrinks [S2]."
    )
    assert _lint(text, vol_change(), RC_CHANGE) == ()


def test_a_contradicting_direction_is_flagged_but_not_blocked():
    text = "After the trade, volatility rises [S1]."
    flags = _lint(text, vol_change())
    assert _codes(flags) == [CONTRADICTING_DIRECTION]
    assert flags[0].statement_ids == ("S1",)
    assert verify(answer(vol_change(), explanation=text), {"t1": reallocation_result()}, BASE).ok


def test_a_label_before_its_words_is_attributed():
    assert _codes(_lint("[S1] shows that volatility increases.", vol_change())) == [
        CONTRADICTING_DIRECTION
    ]
    assert _lint("[S1] shows that volatility decreases.", vol_change()) == ()


def test_each_clause_is_attributed_to_its_own_label():
    # "rises" belongs to S2 (which falls), not to S1
    text = "Volatility falls [S1], while EVCO.DEMO's risk contribution rises [S2]."
    flags = _lint(text, vol_change(), RC_CHANGE)
    assert _codes(flags) == [CONTRADICTING_DIRECTION]
    assert flags[0].statement_ids == ("S2",)


def test_calling_an_actual_change_unchanged_is_flagged():
    assert _codes(_lint("Volatility is unchanged [S1].", vol_change())) == [CONTRADICTING_DIRECTION]


def test_a_direction_for_a_zero_change_is_flagged():
    assert _codes(_lint("The total value falls [S4].", VALUE_CHANGE)) == [CONTRADICTING_DIRECTION]
    assert _lint("The total value stays the same [S4].", VALUE_CHANGE) == ()


def test_drawdown_words_are_read_as_magnitude():
    # -25% -> -20%: the signed change is up, the drawdown is smaller
    assert _lint("The max drawdown shrinks [S3].", DD_CHANGE) == ()
    assert _codes(_lint("The max drawdown deepens [S3].", DD_CHANGE)) == [CONTRADICTING_DIRECTION]


def test_value_statements_have_no_direction():
    assert _lint("EVCO.DEMO's weight falls [S5].", WEIGHT) == ()


def test_a_group_with_opposite_changes_is_not_judged_for_direction():
    reverse = change(
        "S6",
        "annualized_volatility",
        ref("t1", "after.annualized_volatility", "realloc:1"),
        ref("t1", "before.annualized_volatility", CURRENT),
    )
    assert _lint("Volatility rises [S1][S6].", vol_change(), reverse) == ()


def test_a_metric_word_that_no_cited_statement_is_is_flagged():
    flags = _lint("EVCO.DEMO's weight falls sharply [S1].", vol_change())
    assert _codes(flags) == [METRIC_WORD_MISMATCH]
    assert "weight" in flags[0].message


def test_adjacent_labels_share_their_words():
    assert _lint("Volatility and drawdown both improve [S1][S3].", vol_change(), DD_CHANGE) == ()
    assert (
        _lint("Volatility and drawdown both improve [S1] and [S3].", vol_change(), DD_CHANGE) == ()
    )


def test_metric_words_match_their_families():
    assert (
        _lint(
            "The portfolio is volatile [S1].",
            value("S1", "annualized_volatility", "t1", "annualized_volatility", CURRENT),
            result=analysis_result(),
        )
        == ()
    )
    assert _codes(
        _lint(
            "Its beta is high [S1].",
            value("S1", "annualized_volatility", "t1", "annualized_volatility", CURRENT),
            result=analysis_result(),
        )
    ) == [METRIC_WORD_MISMATCH]


@pytest.mark.parametrize(
    "claim",
    [
        "You should sell EVCO.DEMO.",
        "I recommend this trade.",
        "My recommendation is to rebalance.",
        "Returns are guaranteed.",
        "IDX.DEMO will outperform.",
        "Your overall risk score is high.",
        "Your diversification score improves.",
        "You are now well diversified.",
        "This is a risk-free change.",
    ],
)
def test_unsupported_claims_are_flagged(claim):
    flags = _lint(f"Volatility falls [S1]. {claim}", vol_change())
    assert _codes(flags) == [UNSUPPORTED_CLAIM]


def test_neutral_explanations_are_clean():
    text = (
        "Selling half of EVCO.DEMO lowers the portfolio's volatility [S1]. Taxes and fees are not "
        "included, and position counts do not capture ETF overlap or sectors."
    )
    assert _lint(text, vol_change()) == ()
