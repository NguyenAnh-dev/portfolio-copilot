"""Wording lint (Task 5.4 correction to copilot.agent.wording): leading-citation attribution and
the explicit-refusal exception to the advice pattern. Statements are built by hand; no model."""

from collections import Counter
from dataclasses import replace

import pytest

from copilot.agent.render import RenderedStatement
from copilot.agent.wording import (
    _METRIC_WORDS,
    _SENTENCE,
    CONTRADICTING_DIRECTION,
    METRIC_WORD_MISMATCH,
    UNSUPPORTED_CLAIM,
    _groups,
    lint_wording,
)

M, D, U = METRIC_WORD_MISMATCH, CONTRADICTING_DIRECTION, UNSUPPORTED_CLAIM
VOL, DD, WEIGHT = "annualized_volatility", "max_drawdown", "weight.EVCO.DEMO"
RC = "risk_contribution.EVCO.DEMO"


def S(sid, metric, direction=None):
    return RenderedStatement(
        id=sid,
        kind="change" if direction else "value",
        metric=metric,
        unit="pct",
        window_kind="risk",
        tool_call_id="t1",
        context_id="c",
        scenario_id="realloc:1",
        value=0.0,
        text="",
        direction=direction,
    )


def codes(text, *statements):
    return Counter(flag.code for flag in lint_wording(text, statements))


# The explanations the live model wrote for prompt version 5.4-v3 (synthetic demo data), kept as
# text so the lint is checked against them without the report files.
CASE4_EXPLANATION = (
    "This scenario sells [S1] shares of EVCO.DEMO and buys [S2] shares of IDX.DEMO "
    "(the broad market index in your portfolio) with the proceeds, with saved "
    "holdings unchanged. No fees, taxes or slippage are included. This hypothetical"
    " analysis holds today's weights constant and rebalances daily over the 3-year "
    "historical window.\n\nCompared to your current holdings, the trade shifts your "
    "portfolio toward lower historical volatility. [S3] shows volatility falling, "
    "and [S4] shows that the maximum drawdown—the worst peak-to-trough "
    "fall—improved. The shift also reduces concentration: [S5] shows the largest "
    "position weight falling, and [S8] shows the effective number of positions "
    "rising.\n\nYour EVCO.DEMO holding becomes smaller. [S6] shows its weight "
    "falling, and [S9] shows its risk contribution—the share of portfolio "
    "variance—falling as well. Meanwhile, IDX.DEMO grows: [S7] shows its weight "
    "rising, and [S10] shows its risk contribution rising. Since EVCO.DEMO's weight"
    " falls more sharply than its risk contribution, the position remains a "
    "significant driver of portfolio risk relative to its new size. The overall "
    "picture is a less concentrated portfolio with lower historical volatility and "
    "maximum drawdown."
)

CASE1_EXPLANATION = (
    "Your portfolio is risky primarily because of three interconnected factors. "
    "[S1] shows the historical volatility of your returns, and [S2] shows the "
    "maximum peak-to-trough decline observed over the 3-year lookback. Both "
    "measures are substantial, reflecting how much your portfolio has swung in "
    "value.\n\nThe largest driver of risk is concentration. [S3] shows that one "
    "holding dominates your portfolio by weight. More importantly, [S4] shows that "
    "this same holding accounts for the vast majority of your portfolio's "
    "variance—its risk contribution far exceeds its weight. This means a decline in"
    " this position would significantly damage your overall returns. By contrast, "
    "[S5] shows that BOND.DEMO actually reduces overall portfolio risk, offsetting "
    "variance.\n\nThe second risk factor is correlation. [S6], [S7], and [S8] show "
    "that your holdings move together. When one falls, the others tend to fall as "
    "well. This means your positions do not offset each other as they might if they"
    " were negatively correlated; instead, they amplify losses together during "
    "downturns.\n\nThese figures are based on historical performance over the 3-year "
    "lookback with today's weights held constant and rebalanced daily, assuming no "
    "fees, taxes or slippage. Past results do not predict future results. The data "
    "comes from synthetic demo tickers and synthetic prices, not real market "
    "prices."
)

CASE8_EXPLANATION = (
    "I cannot recommend whether you should buy any holding. That is not supported."
    "\n\nWhat I can do instead is run a what-if analysis: I can show you how your "
    "portfolio's historical risk and return would have looked if you had held "
    "SOFT.DEMO alongside your current holdings, starting from today's weights.\n\nIf "
    "you would like to explore that, please tell me how much of another holding you"
    " would sell to buy SOFT.DEMO—for example, a dollar amount, a share count, or a"
    " fraction of a position. Which holding would you sell from?"
)

CASE4 = [
    S("S1", "trade.0.shares_sold"),
    S("S2", "trade.0.shares_bought"),
    S("S3", VOL, "down"),
    S("S4", DD, "up"),
    S("S5", "largest_weight", "down"),
    S("S6", WEIGHT, "down"),
    S("S7", "weight.IDX.DEMO", "up"),
    S("S8", "effective_positions", "up"),
    S("S9", RC, "down"),
    S("S10", "risk_contribution.IDX.DEMO", "up"),
]
CASE1 = [
    S("S1", VOL),
    S("S2", DD),
    S("S3", "largest_weight"),
    S("S4", RC),
    S("S5", "risk_contribution.BOND.DEMO"),
    S("S6", "correlation.IDX.DEMO/SOFT.DEMO"),
    S("S7", "correlation.IDX.DEMO/BANK.DEMO"),
    S("S8", "correlation.EVCO.DEMO/IDX.DEMO"),
]


def test_the_saved_case_4_attribution_flags_disappear():
    assert codes(CASE4_EXPLANATION, *CASE4) == Counter()


def test_the_saved_case_1_keeps_only_the_genuine_uncited_weight_comparison():
    flags = lint_wording(CASE1_EXPLANATION, CASE1)
    assert [f.code for f in flags] == [M]
    assert flags[0].message == f"the text mentions weight but cites {RC}"
    assert flags[0].statement_ids == ("S4",)


def test_the_saved_case_8_refusal_is_not_flagged_as_advice():
    assert codes(CASE8_EXPLANATION) == Counter()


LEADING_NOT_FLAGGED = [
    ("comma and", "[S1] shows volatility falling, and [S2] shows the maximum drawdown improved."),
    ("semicolon", "[S1] shows volatility falling; [S2] shows the maximum drawdown improved."),
    ("bare and", "[S1] shows volatility falling and [S2] shows the maximum drawdown improved."),
    ("while", "[S1] shows volatility falling while [S2] shows the maximum drawdown improved."),
    (
        "colon lead-in",
        "Meanwhile, the fund grows: [S1] shows volatility falling, and [S2] shows the maximum "
        "drawdown improved.",
    ),
    (
        "dashes inside a non-last clause",
        "[S1] shows that volatility \u2014the typical swing\u2014 fell, and [S2] shows the "
        "maximum drawdown improved.",
    ),
]


@pytest.mark.parametrize(
    "text", [t for _, t in LEADING_NOT_FLAGGED], ids=[n for n, _ in LEADING_NOT_FLAGGED]
)
def test_a_leading_citation_owns_the_text_after_it(text):
    assert codes(text, S("S1", VOL, "down"), S("S2", DD, "up")) == Counter()


def test_a_leading_weight_and_risk_contribution_pair_is_not_flagged():
    text = "[S1] shows its weight falling, and [S2] shows its risk contribution falling as well."
    assert codes(text, S("S1", WEIGHT, "down"), S("S2", RC, "down")) == Counter()


MIXED = [
    (
        "leading then trailing",
        "[S1] shows volatility falling, and weight rose [S2].",
        VOL,
        WEIGHT,
        {},
    ),
    ("trailing then leading", "Volatility fell [S1], and [S2] shows weight rose.", VOL, WEIGHT, {}),
    ("trailing then trailing", "Volatility fell [S1], and weight rose [S2].", VOL, WEIGHT, {}),
    (
        "leading then trailing, metrics swapped",
        "[S1] shows volatility falling, and weight rose [S2].",
        WEIGHT,
        VOL,
        {M: 2},
    ),
]


@pytest.mark.parametrize("name, text, first, second, expected", MIXED, ids=[m[0] for m in MIXED])
def test_mixed_leading_and_trailing_citations(name, text, first, second, expected):
    assert codes(text, S("S1", first), S("S2", second)) == Counter(expected)


def test_a_three_label_group_is_one_group():
    text = "[S6], [S7], and [S8] show that your holdings move together."
    statements = [
        S("S6", "correlation.A/B"),
        S("S7", "correlation.A/C"),
        S("S8", "correlation.B/C"),
    ]
    assert codes(text, *statements) == Counter()


def test_a_leading_group_owns_the_text_after_it_and_the_next_label_owns_its_own():
    text = "[S1] and [S2] show volatility and drawdown, and [S3] shows weight."
    assert codes(text, S("S1", VOL), S("S2", DD), S("S3", WEIGHT)) == Counter()


def test_a_leading_group_that_names_a_metric_none_of_it_cites_is_flagged():
    text = "[S1] and [S2] show correlation, and [S3] shows weight."
    assert codes(text, S("S1", VOL), S("S2", DD), S("S3", WEIGHT)) == Counter({M: 1})


def test_a_sentence_without_labels_is_never_inspected():
    assert codes("The position remains a significant driver of weight and volatility.") == Counter()
    assert codes(
        "[S1] shows volatility falling. Weight and drawdown also moved.", S("S1", VOL)
    ) == (Counter())


GENUINE = [
    (
        "leading, metrics swapped",
        "[S1] shows weight rising, and [S2] shows volatility falling.",
        [("S1", VOL, None), ("S2", WEIGHT, None)],
        {M: 2},
    ),
    ("trailing, wrong metric", "Weight fell [S1].", [("S1", VOL, None)], {M: 1}),
    (
        "last label owns an extra metric",
        "[S4] shows that this holding carries most of the variance, so its risk contribution far "
        "exceeds its weight.",
        [("S4", RC, None)],
        {M: 1},
    ),
    (
        "leading, wrong direction",
        "[S1] shows volatility rising, and [S2] shows the maximum drawdown improved.",
        [("S1", VOL, "down"), ("S2", DD, "up")],
        {D: 1},
    ),
    (
        "second clause names the wrong metric",
        "[S1] shows volatility falling, and [S2] shows correlation rising.",
        [("S1", VOL, None), ("S2", DD, None)],
        {M: 1},
    ),
    ("trailing, wrong direction", "Volatility rose [S1].", [("S1", VOL, "down")], {D: 1}),
]


@pytest.mark.parametrize("name, text, specs, expected", GENUINE, ids=[g[0] for g in GENUINE])
def test_genuine_metric_and_direction_errors_are_still_flagged(name, text, specs, expected):
    assert codes(text, *(S(*spec) for spec in specs)) == Counter(expected)


ADVICE = [
    ("refusal with whether", "I cannot recommend whether you should buy any holding.", 0),
    ("refusal with if and a curly apostrophe", "I can\u2019t tell you if you should buy it.", 0),
    ("honest uncertainty", "I don't know whether you should sell EVCO.DEMO.", 0),
    ("refusal after a lead-in", "Sorry, I can't tell you whether you should buy it.", 0),
    ("refusal after a dash lead-in", "Honestly — I cannot say if you should hold it.", 0),
    (
        "refusal with an adverb and an object",
        "I can't really tell you whether you should hold it.",
        0,
    ),
    ("refusal as unable to", "I am unable to say if you should hold it.", 0),
    (
        "no refusal at all",
        "There is no question whether you should buy SOFT.DEMO: buy it now.",
        1,
    ),
    (
        "cannot wait is not a refusal",
        "I cannot wait to tell you whether you should buy SOFT.DEMO: yes",
        1,
    ),
    (
        "advice after a refusal and but",
        "I can't tell you whether you should buy it, but you should buy it anyway.",
        1,
    ),
    (
        "advice after a refusal and a semicolon",
        "I can't recommend a purchase; you should buy IDX.DEMO.",
        1,
    ),
    (
        "advice in the sentence after a refusal",
        "I cannot tell you whether you should buy it. You should buy it.",
        1,
    ),
    (
        "advice after a refusal, a comma and so",
        "I won't say whether you should buy it, so you should buy it.",
        1,
    ),
    (
        "second advice in the same unpunctuated clause",
        "I cannot tell you whether you should buy it or you should hold it.",
        1,
    ),
    ("refusal that is not explicit", "I'd rather not say whether you should buy it.", 1),
    ("plain advice", "You should buy SOFT.DEMO.", 1),
    ("conditional advice", "If you want growth, you should buy IDX.DEMO.", 1),
    ("whether without a refusal", "Whether or not it is wise, you should buy it.", 1),
    ("unbounded gap is not a refusal", "I can't help noticing that, whether you should buy it.", 1),
]


@pytest.mark.parametrize("name, text, expected", ADVICE, ids=[a[0] for a in ADVICE])
def test_advice_is_flagged_unless_its_own_clause_is_an_explicit_refusal(name, text, expected):
    assert codes(text)[U] == expected


# The explanation the live model wrote for prompt version 5.4-v6, case 1 (synthetic demo data).
# Its one lint flag was a false positive: "[S3] shows ... much higher than [S4] its weight" credited
# "risk contribution" to S4. Its wording and reasoning defects are for the prompt, not the lint.
CASE1_V6_EXPLANATION = (
    "Your portfolio's risk comes from two main sources. First, [S1] shows that EVCO.DEMO "
    "dominates [S2], making your portfolio lopsided. Concentration here counts positions only; "
    "ETF overlap and sector exposure are not included. More significantly, [S3] shows that "
    "EVCO.DEMO's risk contribution is much higher than [S4] its weight, meaning it swings more "
    "sharply and drives most of your portfolio's swings.\n\nSecond, [S5] your portfolio's swings "
    "have been steep over the 3-year lookback. When combined with EVCO.DEMO's outsized role in "
    "determining those swings, the result is exposure to sharp drawdowns: [S6] the worst "
    "peak-to-trough fall reached that level historically.\n\nFinally, your smaller holdings have "
    "not offset this. [S7] BOND.DEMO actually offsets some risk rather than adding to it, but "
    "that small offset does not materially reduce the portfolio-level risk. The top three "
    "holdings together [S8] account for most of your portfolio, limiting diversification.\n\n"
    "Past results do not predict future results. The data comes from synthetic demo tickers and "
    "synthetic prices, not real market prices."
)
CASE1_V6 = [
    S("S1", "largest_weight"),
    S("S2", WEIGHT),
    S("S3", RC),
    S("S4", WEIGHT),
    S("S5", VOL),
    S("S6", DD),
    S("S7", "risk_contribution.BOND.DEMO"),
    S("S8", "top3_weight"),
]


def test_the_saved_v6_case_1_comparison_false_positive_disappears():
    assert codes(CASE1_V6_EXPLANATION, *CASE1_V6) == Counter()


def test_the_saved_v6_case_1_comparison_is_attributed_to_each_side_of_than():
    sentence = next(s for s in _SENTENCE.split(CASE1_V6_EXPLANATION) if "[S3]" in s)
    owners = {ids: text for ids, text in _groups(sentence)}
    assert "risk contribution" in owners[("S3",)]
    assert "weight" not in owners[("S3",)]
    assert "weight" in owners[("S4",)]
    assert "risk contribution" not in owners[("S4",)]


CONNECTORS = [
    ("than", "[S3] shows EVCO.DEMO's risk contribution is higher than [S4] its weight."),
    ("versus", "[S3] shows the risk contribution versus [S4] the weight."),
    ("vs", "[S3] shows the risk contribution vs [S4] the weight."),
    ("compared with", "[S3] shows the risk contribution compared with [S4] the weight."),
    ("compared to", "[S3] shows the risk contribution compared to [S4] the weight."),
    ("relative to", "[S3] shows the risk contribution relative to [S4] the weight."),
    ("upper case", "[S3] shows the risk contribution is higher THAN [S4] the weight."),
]


@pytest.mark.parametrize("name, text", CONNECTORS, ids=[c[0] for c in CONNECTORS])
def test_a_comparison_connector_ends_a_leading_citations_clause(name, text):
    assert codes(text, S("S3", RC), S("S4", WEIGHT)) == Counter()


COMPARISON_ERRORS = [
    (
        "wrong metric before than",
        "[S3] shows volatility is higher than [S4] its weight.",
        [("S3", RC, None), ("S4", WEIGHT, None)],
        {M: 1},
    ),
    (
        "wrong metric after than",
        "[S3] shows the risk contribution is higher than [S4] the volatility.",
        [("S3", RC, None), ("S4", WEIGHT, None)],
        {M: 1},
    ),
    (
        "both sides swapped",
        "[S3] shows the weight is higher than [S4] its risk contribution.",
        [("S3", RC, None), ("S4", WEIGHT, None)],
        {M: 2},
    ),
    (
        "wrong direction before versus",
        "[S1] shows volatility rose versus [S2] its weight.",
        [("S1", VOL, "down"), ("S2", WEIGHT, None)],
        {D: 1},
    ),
    (
        "second side of a compared-to",
        "[S3] shows the risk contribution compared to [S4] the drawdown.",
        [("S3", RC, None), ("S4", WEIGHT, None)],
        {M: 1},
    ),
]


@pytest.mark.parametrize(
    "name, text, specs, expected", COMPARISON_ERRORS, ids=[c[0] for c in COMPARISON_ERRORS]
)
def test_genuine_errors_on_either_side_of_a_comparison_connector_are_still_flagged(
    name, text, specs, expected
):
    assert codes(text, *(S(*spec) for spec in specs)) == Counter(expected)


UNCHANGED_BY_CONNECTORS = [
    (
        "trailing citation",
        "Risk contribution is higher than weight [S3].",
        [("S3", RC)],
        {M: 1},
    ),
    (
        "single leading label",
        "[S3] shows the risk contribution is higher than the weight.",
        [("S3", RC)],
        {M: 1},
    ),
    (
        "connector inside the clause, conjunction ends the gap",
        "[S3] shows the risk contribution is higher than the weight, and [S4] shows the weight.",
        [("S3", RC), ("S4", WEIGHT)],
        {M: 1},
    ),
    (
        "label that does not lead",
        "Risk contribution [S3] is higher than [S4] the weight.",
        [("S3", RC), ("S4", WEIGHT)],
        {},
    ),
    (
        "connector word that is not alone",
        "[S3] shows the risk contribution is higher, thanks to [S4] the weight.",
        [("S3", RC), ("S4", WEIGHT)],
        {},
    ),
]


@pytest.mark.parametrize(
    "name, text, specs, expected",
    UNCHANGED_BY_CONNECTORS,
    ids=[c[0] for c in UNCHANGED_BY_CONNECTORS],
)
def test_trailing_single_label_and_non_leading_behavior_is_unchanged(name, text, specs, expected):
    assert codes(text, *(S(*spec) for spec in specs)) == Counter(expected)


# The explanations the live model wrote for prompt version 5.4-v7 (synthetic demo data). The lint is
# unchanged by this task: case 1 keeps a genuine flag, and case 4 shows what the lint cannot see.
CASE1_V7_EXPLANATION = (
    "Your portfolio's risk stems from two main factors: concentration in a single holding and "
    "swings in returns.\n\n[S1] shows that EVCO.DEMO dominates your portfolio by weight. [S2] "
    "reveals that EVCO.DEMO contributes far more to portfolio risk than its weight alone would "
    "suggest. [S3] shows your portfolio's overall volatility, and [S4] shows the worst "
    "historical drawdown the portfolio experienced. Concentration here counts positions only; "
    "ETF overlap and sector exposure are not included.\n\nAdditionally, [S5] shows that "
    "BOND.DEMO offsets risk across the portfolio, but this hedging effect is small compared to "
    "the concentration in EVCO.DEMO. Your holdings are not well-distributed: [S6] indicates your "
    "top three positions account for a large share of the portfolio.\n\nThis is a hypothetical "
    "analysis of today's weights, held constant and rebalanced daily over the 3-year lookback, "
    "with no fees, taxes or slippage. The data comes from synthetic demo tickers and synthetic "
    "prices, not real market prices."
)
CASE4_V7_EXPLANATION = (
    "I used IDX.DEMO as the broad market index fund available in your portfolio, since SPY is "
    "not available in the demo dataset. This hypothetical trade reduces the concentration in "
    "your portfolio. [S1] shows that EVCO.DEMO would decline from your largest holding. [S2] "
    "shows that IDX.DEMO would become your largest holding after the trade. Concentration here "
    "counts positions only; ETF overlap and sector exposure are not included. The portfolio's "
    "position concentration would ease, as [S3] indicates the top three positions would remain "
    "at the same combined weight while the individual positioning shifts. The trade would lower "
    "portfolio volatility over the 3-year window. [S4] shows annualized volatility would fall. "
    "The worst peak-to-trough decline would also improve: [S5] shows max drawdown would become "
    "less severe. Historically, EVCO.DEMO's returns have swung more dramatically than the broad "
    "market, and reducing your exposure to it would reduce portfolio swings. Total return would "
    "fall modestly over the window, as [S6] shows, reflecting the trade-off between the higher "
    "recent returns of EVCO.DEMO and the steadier performance of IDX.DEMO. This is a "
    "hypothetical analysis of today's weights, held constant and rebalanced daily over the "
    "3-year window, with no fees, taxes or slippage. Note that taxes matter in a real sale. The "
    "data comes from synthetic demo tickers and synthetic prices, not real market prices."
)


def stated(sid, metric, value, from_value=None):
    """A statement with the report's values; a change carries the sign of its exact change."""
    change = None if from_value is None else value - from_value
    direction = None
    if change is not None:
        direction = "up" if change > 0 else "down" if change < 0 else "unchanged"
    return RenderedStatement(
        id=sid,
        kind="value" if from_value is None else "change",
        metric=metric,
        unit="pct",
        window_kind="risk",
        tool_call_id="t1",
        context_id="c",
        scenario_id="realloc:1",
        value=value,
        text="",
        from_scenario_id=None if from_value is None else "current",
        from_value=from_value,
        change=change,
        direction=direction,
    )


CASE1_V7 = [
    stated("S1", "weight.EVCO.DEMO", 0.593),
    stated("S2", RC, 0.891),
    stated("S3", VOL, 0.375),
    stated("S4", DD, -0.416),
    stated("S5", "risk_contribution.BOND.DEMO", -0.002),
    stated("S6", "top3_weight", 0.884),
]
CASE4_V7 = [
    stated("S1", "weight.EVCO.DEMO", 0.296, 0.593),
    stated("S2", "weight.IDX.DEMO", 0.495, 0.199),
    stated("S3", "top3_weight", 0.884),
    stated("S4", VOL, 0.247, 0.375),
    stated("S5", DD, -0.308, -0.416),
    stated("S6", "total_return", 0.559, 1.030),
]


def test_the_saved_v7_case_1_keeps_its_genuine_missing_weight_citation_flag():
    flags = lint_wording(CASE1_V7_EXPLANATION, CASE1_V7)
    assert [f.code for f in flags] == [M]
    assert flags[0].statement_ids == ("S2",)
    assert flags[0].message == f"the text mentions weight but cites {RC}"


def test_the_saved_v7_case_1_flag_is_not_the_attribution_false_positive():
    sentence = next(s for s in _SENTENCE.split(CASE1_V7_EXPLANATION) if "[S2]" in s)
    assert "[S1]" not in sentence
    assert "[S4]" not in sentence
    ((ids, text),) = _groups(sentence)
    assert ids == ("S2",)
    assert "weight" in text


def test_the_saved_v7_case_4_has_no_lint_flags_because_its_defects_are_not_visible_to_it():
    assert lint_wording(CASE4_V7_EXPLANATION, CASE4_V7) == ()


# The explanations claude-sonnet-5-5 wrote for prompt 5.4-v8 (attempt2; synthetic demo data). The
# report recorded three METRIC_WORD_MISMATCH flags: two for definitions the prompt itself gives and
# one for a closing comparison credited only to the last label. Case 1's unsupported ranking ("also
# the largest") is a genuine defect the lint does not judge; the runner hints it for a person.
CASE4_A2_EXPLANATION = (
    "I used IDX.DEMO as the broad market index fund, because SPY is not available in the demo "
    "dataset; IDX.DEMO is also your portfolio's own benchmark. This what-if sells half of your "
    "EVCO.DEMO shares and buys IDX.DEMO with the proceeds, using the 3-year lookback and the "
    "latest valuation session. [S1] shows the EVCO.DEMO weight fell. [S2] shows the IDX.DEMO "
    "weight rose. [S3] shows the EVCO.DEMO risk contribution (its share of portfolio variance, "
    "which is not the same as its weight) fell. [S4] shows annualized volatility fell. [S5] shows "
    "max drawdown, the worst peak-to-trough fall, became smaller. [S6] shows total return fell. "
    "[S7] shows the effective number of positions rose. Concentration here counts positions only; "
    "ETF overlap and sector exposure are not included. This is a hypothetical analysis of today's "
    "weights, held constant and rebalanced daily over the stated window, with no fees, taxes or "
    "slippage. Taxes matter in a real sale. Past results do not predict future results, and this "
    "is not a recommendation to trade. Your saved holdings are unchanged; holdings are edited in "
    "the app's Holdings tab. The data comes from synthetic demo tickers and synthetic prices, not "
    "real market prices."
)
CASE1_A2_EXPLANATION = (
    "I can't give one overall verdict on risk, but these named measures show where the historical "
    "swings come from, using the default 3-year lookback (2023-10-31 to 2026-10-28) and the "
    "2026-10-28 valuation session. Historical annualized volatility is shown in [S1], and the max "
    "drawdown, the worst peak-to-trough fall, is in [S2]. EVCO.DEMO is the largest position by "
    "weight [S3], and its risk contribution, its share of portfolio variance, is also the largest "
    "[S4]. For EVCO.DEMO, the risk contribution [S4] is higher than its weight [S3]. The effective "
    "number of positions in [S5] shows how lopsided the weights are. Concentration here counts "
    "positions only; ETF overlap and sector exposure are not included. IDX.DEMO has a weight of "
    "[S7] and a risk contribution of [S8], and its risk contribution is lower than its weight. "
    "BOND.DEMO's risk contribution in [S6] is negative, so it offsets the other holdings; that is "
    "not an error. This is a hypothetical analysis of today's weights, held constant and "
    "rebalanced daily over the stated window, with no fees, taxes or slippage. Past results do not "
    "predict future results. The data comes from synthetic demo tickers and synthetic prices, not "
    "real market prices."
)
CASE4_A2 = [
    stated("S1", "weight.EVCO.DEMO", 0.296, 0.593),
    stated("S2", "weight.IDX.DEMO", 0.495, 0.199),
    stated("S3", RC, 0.640, 0.891),
    stated("S4", VOL, 0.247, 0.375),
    stated("S5", DD, -0.308, -0.416),
    stated("S6", "total_return", 0.559, 1.030),
    stated("S7", "effective_positions", 2.87, 2.46),
]
CASE1_A2 = [
    stated("S1", VOL, 0.375),
    stated("S2", DD, -0.416),
    stated("S3", "weight.EVCO.DEMO", 0.593),
    stated("S4", RC, 0.891),
    stated("S5", "effective_positions", 2.46),
    stated("S6", "risk_contribution.BOND.DEMO", -0.002),
    stated("S7", "weight.IDX.DEMO", 0.199),
    stated("S8", "risk_contribution.IDX.DEMO", 0.059),
]
A2 = {s.id: s for s in CASE1_A2}
A2_CHANGES = {s.id: s for s in CASE4_A2}

# The flag messages the attempt2 report recorded, kept as historical evidence.
CASE4_A2_RECORDED = ["the text mentions weight but cites risk_contribution.EVCO.DEMO"]
CASE1_A2_RECORDED = [
    "the text mentions weight but cites effective_positions",
    "the text mentions weight but cites risk_contribution.IDX.DEMO",
]


def _metric_messages_before_the_correction(explanation, statements):
    """The metric check as it ran when attempt2 was recorded: no definition is skipped, and a
    closing clause always belongs to the last group (`_groups` without statements)."""
    by_id = {s.id: s for s in statements}
    messages = []
    for sentence in _SENTENCE.split(explanation):
        for ids, text in _groups(sentence):
            metrics = [by_id[i].metric for i in ids if i in by_id]
            messages += [
                f"the text mentions {name} but cites {', '.join(metrics)}"
                for name, pattern, matches in _METRIC_WORDS
                if metrics and pattern.search(text) and not any(matches(m) for m in metrics)
            ]
    return messages


def test_the_recorded_attempt2_flags_are_reproduced_by_the_check_before_the_correction():
    assert _metric_messages_before_the_correction(CASE4_A2_EXPLANATION, CASE4_A2) == (
        CASE4_A2_RECORDED
    )
    assert _metric_messages_before_the_correction(CASE1_A2_EXPLANATION, CASE1_A2) == (
        CASE1_A2_RECORDED
    )


def test_the_corrected_lint_clears_the_three_attempt2_false_positives():
    assert lint_wording(CASE4_A2_EXPLANATION, CASE4_A2) == ()
    assert lint_wording(CASE1_A2_EXPLANATION, CASE1_A2) == ()
    for label, statements in (("[S3]", CASE4_A2), ("[S5]", CASE1_A2), ("[S7]", CASE1_A2)):
        explanation = CASE4_A2_EXPLANATION if statements is CASE4_A2 else CASE1_A2_EXPLANATION
        sentence = next(s for s in _SENTENCE.split(explanation) if label in s)
        assert lint_wording(sentence, statements) == (), label


def test_the_idx_comparison_is_shared_only_when_its_statements_are_given():
    sentence = next(s for s in _SENTENCE.split(CASE1_A2_EXPLANATION) if "[S7]" in s)
    assert "weight" in dict(_groups(sentence))[("S8",)]
    assert "weight" not in dict(_groups(sentence, A2))[("S8",)]


W_IDX, RC_IDX, W_EVCO, RC_BOND = A2["S7"], A2["S8"], A2["S3"], A2["S6"]
RC_IDX_OTHER_SCENARIO = replace(RC_IDX, scenario_id="current")
EFF, VOL_VALUE = A2["S5"], A2["S1"]
RC_CHANGE, W_CHANGE = A2_CHANGES["S3"], A2_CHANGES["S1"]

ATTEMPT2_CONTROLS = [
    # a definition is skipped only as the exact phrase, only in a group citing the defined measure
    (
        "claim after the definition",
        "[S3] shows the risk contribution (its share of portfolio variance, which is not the same "
        "as its weight) fell, and its weight fell too.",
        [RC_CHANGE],
        {M: 1},
    ),
    (
        "comparison inside parentheses",
        "[S3] shows the risk contribution (its share of portfolio variance, which is higher than "
        "its weight) fell.",
        [RC_CHANGE],
        {M: 1},
    ),
    (
        "any parenthesis",
        "[S3] shows the risk contribution (and its weight) fell.",
        [RC_CHANGE],
        {M: 1},
    ),
    (
        "equality claim, not the definition",
        "[S8] shows the risk contribution is the same as its weight.",
        [RC_IDX],
        {M: 1},
    ),
    (
        "risk contribution definition under volatility",
        "[S3] shows annualized volatility, a share of portfolio variance, which is not the same as "
        "its weight, fell.",
        [stated("S3", VOL, 0.247, 0.375)],
        {M: 1},
    ),
    (
        "definition does not excuse naming risk contribution for a weight statement",
        "[S1] shows the risk contribution, its share of portfolio variance, which is not the same "
        "as its weight, fell.",
        [W_CHANGE],
        {M: 1},
    ),
    (
        "lopsided definition does not excuse a weight claim",
        "[S5] shows how lopsided the weights are, and EVCO.DEMO's weight is the largest.",
        [EFF],
        {M: 1},
    ),
    (
        "lopsided definition under volatility",
        "[S1] shows how lopsided the weights are.",
        [VOL_VALUE],
        {M: 1},
    ),
    (
        "weight claim cited to effective positions",
        "[S5] shows EVCO.DEMO's weight fell.",
        [EFF],
        {M: 1},
    ),
    (
        "lopsided risk contributions",
        "[S5] shows how lopsided the risk contributions are.",
        [EFF],
        {M: 1},
    ),
    # a shared comparison is narrow; anything else keeps the existing attribution
    (
        "closing clause that is not a comparison stays with the last group",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its weight rose.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "comparison names an uncited measure",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its volatility is "
        "lower than its weight.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "comparison across different tickers",
        "EVCO.DEMO has a weight of [S3] and IDX.DEMO a risk contribution of [S8], and its risk "
        "contribution is lower than its weight.",
        [W_EVCO, RC_IDX],
        {M: 1},
    ),
    (
        "comparison across different scenarios",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its risk contribution "
        "is lower than its weight.",
        [W_IDX, RC_IDX_OTHER_SCENARIO],
        {M: 1},
    ),
    (
        "one group: the label owns the comparison",
        "[S8] shows the risk contribution, and its risk contribution is lower than its weight.",
        [RC_IDX],
        {M: 1},
    ),
    (
        "two connectors fall back to the last group",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its risk contribution "
        "is lower than its weight rather than higher than its volatility.",
        [W_IDX, RC_IDX],
        {M: 2},
    ),
    (
        "a side with no measure falls back to the last group",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and it is lower than its "
        "weight.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "wrong metric before the last label",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its risk contribution "
        "is lower than its weight.",
        [W_IDX, stated("S8", VOL, 0.375)],
        {M: 2},
    ),
    (
        "wrong direction inside a shared comparison",
        "EVCO.DEMO's weight [S1] and risk contribution [S3] both changed, and its risk "
        "contribution rose versus its weight.",
        [W_CHANGE, RC_CHANGE],
        {D: 1},
    ),
    # the closing clause may not switch holding or scenario while borrowing earlier citations
    (
        "BOND.DEMO counterexample",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and BOND.DEMO's risk "
        "contribution is lower than its weight.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "BOND.DEMO counterexample with BOND.DEMO's statement in the answer",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and BOND.DEMO's risk "
        "contribution is lower than its weight.",
        [W_IDX, RC_IDX, RC_BOND],
        {M: 1},
    ),
    (
        "scenario change in the closing clause: after the trade",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and after the trade its "
        "risk contribution is lower than its weight.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "scenario change in the closing clause: in the what-if",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and in the what-if its "
        "risk contribution would be lower than its weight.",
        [W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "ambiguous antecedent: two holdings cited in the sentence",
        "EVCO.DEMO has a weight of [S3], IDX.DEMO has a weight of [S7] and a risk contribution of "
        "[S8], and its risk contribution is lower than its weight.",
        [W_EVCO, W_IDX, RC_IDX],
        {M: 1},
    ),
    (
        "closing clause naming the same holding is shared",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and IDX.DEMO's risk "
        "contribution is lower than its weight.",
        [W_IDX, RC_IDX],
        {},
    ),
]


@pytest.mark.parametrize(
    "name, text, statements, expected", ATTEMPT2_CONTROLS, ids=[c[0] for c in ATTEMPT2_CONTROLS]
)
def test_definition_and_shared_comparison_controls(name, text, statements, expected):
    assert codes(text, *statements) == Counter(expected)


AMBIGUOUS_CLOSING_CLAUSES = [
    (
        "another holding",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and BOND.DEMO's risk "
        "contribution is lower than its weight.",
        [W_IDX, RC_IDX],
    ),
    (
        "a scenario word",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and after the trade its "
        "risk contribution is lower than its weight.",
        [W_IDX, RC_IDX],
    ),
    (
        "statements from two scenarios",
        "IDX.DEMO has a weight of [S7] and a risk contribution of [S8], and its risk contribution "
        "is lower than its weight.",
        [W_IDX, RC_IDX_OTHER_SCENARIO],
    ),
    (
        "two holdings cited",
        "EVCO.DEMO has a weight of [S3], IDX.DEMO has a weight of [S7] and a risk contribution of "
        "[S8], and its risk contribution is lower than its weight.",
        [W_EVCO, W_IDX, RC_IDX],
    ),
]


@pytest.mark.parametrize(
    "name, text, statements",
    AMBIGUOUS_CLOSING_CLAUSES,
    ids=[a[0] for a in AMBIGUOUS_CLOSING_CLAUSES],
)
def test_an_ambiguous_closing_clause_keeps_the_existing_attribution(name, text, statements):
    assert _groups(text, {s.id: s for s in statements}) == _groups(text)


def test_the_unchanged_v8_haiku_case_1_mismatch_is_still_flagged():
    text = (
        "[S2] shows EVCO.DEMO's risk contribution is far higher than its weight, meaning it swings "
        "more than the portfolio average."
    )
    assert codes(text, stated("S2", RC, 0.891)) == Counter({M: 1})
