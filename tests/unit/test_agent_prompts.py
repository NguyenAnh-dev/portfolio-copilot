"""The system prompt (Task 5.4): offline checks that it is stable, figure-free and covers each
element the plan lists. What the model does with it is checked by hand (scripts/prompt_check.py)."""

import re

import pytest

from copilot.agent.loop import COMPOSE_ANSWER
from copilot.agent.prompts import PROMPT_VERSION, SYSTEM_PROMPT
from copilot.agent.verifier import figures_in_prose
from copilot.tools import TOOL_NAMES


def test_the_prompt_version_is_pinned():
    assert PROMPT_VERSION == "5.4-v9"


def test_the_prompt_is_one_nonempty_constant_string():
    assert isinstance(SYSTEM_PROMPT, str)
    assert len(SYSTEM_PROMPT.split()) > 300
    assert SYSTEM_PROMPT == SYSTEM_PROMPT.strip() + "\n"


def test_the_prompt_contains_no_figures_of_its_own():
    assert figures_in_prose(SYSTEM_PROMPT) == []


def test_the_prompt_has_no_dates_or_per_session_content():
    assert not re.search(r"\d{4}-\d{2}-\d{2}", SYSTEM_PROMPT)
    assert "realloc:" not in SYSTEM_PROMPT


@pytest.mark.parametrize("name", [*TOOL_NAMES, COMPOSE_ANSWER])
def test_every_tool_the_agent_has_is_named_in_the_prompt(name):
    assert name in SYSTEM_PROMPT


@pytest.mark.parametrize(
    "element, phrase",
    [
        ("capabilities", "What you can do"),
        ("unsupported topics", "Not supported"),
        ("statement rule", "tool_call_id"),
        ("explanation labels", "[S1]"),
        ("figures stay out of prose", "must not contain any analytical figure"),
        ("hypothetical labeling", "hypothetical and historical"),
        ("assumptions", "no fees"),
        ("warnings", "Surface every warning"),
        ("clarification policy", "one clarifying question"),
        ("named risk measures", "never as one overall"),
        ("position concentration wording", "ETF overlap and sector exposure are not"),
        ("negative risk contribution", "negative risk contribution"),
        ("no advice", "never tell the user what to buy, sell or hold"),
        ("no write path", "cannot add, edit or delete holdings"),
        ("refresh after edits", "call the tools again"),
    ],
)
def test_the_prompt_covers_each_element_the_plan_lists(element, phrase):
    assert phrase.lower() in " ".join(SYSTEM_PROMPT.lower().split()), element


@pytest.mark.parametrize(
    "measure", ["volatility", "max drawdown", "concentration", "risk contribution"]
)
def test_the_four_named_risk_measures_are_all_explained(measure):
    assert measure in SYSTEM_PROMPT.lower()


def test_a_clarifying_question_is_sent_through_compose_answer_with_no_statements():
    prompt = " ".join(SYSTEM_PROMPT.split())
    assert (
        "Ask one clarifying question without calling any data tools. "
        "Submit it through compose_answer with an empty statements list." in prompt
    )


def _prompt_text():
    return " ".join(SYSTEM_PROMPT.split())


# Task 5.4, prompt 5.4-v8: the quantity rules were consolidated into one paragraph. The tests below
# keep each earlier requirement; the individual words the old text named are now checked where they
# are detected, in tests/unit/test_prompt_check.py (test_every_word_the_earlier_prompts_named_...).
@pytest.mark.parametrize("example", ["two-thirds", "double", "twice as large", "a majority"])
def test_the_prompt_forbids_quantities_written_as_words(example):
    assert f'"{example}"' in _prompt_text()


def test_the_prompt_treats_words_that_size_a_figure_as_figures():
    prompt = _prompt_text()
    assert "Quantities in words are figures too: no fractions, proportions, multiples or sizes" in (
        prompt
    )
    # a hedged quantity is still a figure
    assert '"about a third"' in prompt
    assert "If a result seems to need more than that, cite the statement and stop" in prompt
    assert "Describe a result by direction, sign or rank" in prompt
    for allowed in ("larger", "largest", "higher", "lower"):
        assert allowed in prompt.split("Examples: ", 1)[1].split(". If a result", 1)[0]


def test_the_prompt_requires_the_synthetic_data_disclosure_in_the_explanation():
    prompt = _prompt_text()
    assert "Data source. Whenever a tool result's context names its data source" in prompt
    assert "as synthetic demo data" in prompt
    assert "the explanation must say so in one plain sentence" in prompt
    assert "not real market prices" in prompt
    assert "in every answer that cites statements" in prompt


def test_the_prompt_asks_for_both_statements_when_comparing_measures():
    prompt = _prompt_text()
    assert (
        "Cite every supporting statement in that sentence, matching the subject and scenario of "
        "each claim." in prompt
    )
    assert "A comparison between two measures requires both supporting labels." in prompt
    assert (
        "Do not turn risk contribution into an additional claim about a holding's own volatility"
        in prompt
    )


def test_the_prompt_bans_guarantee_wording_even_when_negated():
    prompt = _prompt_text()
    assert 'Do not use "guarantee" or "guaranteed", even negated' in prompt
    assert 'say a pattern "may not continue"' in prompt


def test_a_sale_without_an_amount_asks_only_how_much_and_never_assumes_a_destination():
    prompt = _prompt_text()
    assert (
        "One question at a time. Ask exactly one question: one sentence with one question mark."
        in prompt
    )
    assert "ask only how much (a share count, a fraction or a dollar amount)" in prompt
    assert "do not ask for a buy ticker" in prompt
    assert "do not assume a destination" in prompt
    assert "ask for the buy ticker in a separate question" in prompt
    assert "an S&P 500 ETF, which means SPY" in prompt
    assert "state the defaults you will use" not in prompt


@pytest.mark.parametrize("example", ["a majority", "most of"])
def test_the_prompt_forbids_words_that_size_a_whole_or_a_difference(example):
    prompt = _prompt_text()
    assert f'"{example}"' in prompt
    assert "and no word that says how big, how strong or how fast something is" in prompt


def test_the_prompt_says_sizing_words_are_figures_and_to_let_the_statements_show_how_much():
    prompt = _prompt_text()
    assert "the app shows the amount" in prompt
    assert "cite the statement and stop" in prompt
    assert "Examples: higher, lower, larger, smaller, rose, fell, unchanged" in prompt
    assert "largest, smallest" in prompt


def test_a_comparison_sentence_must_carry_both_labels_and_the_single_statement_rule_is_gone():
    prompt = _prompt_text()
    assert "Cite every supporting statement in that sentence" in prompt
    assert "A comparison between two measures requires both supporting labels." in prompt
    assert "unless one cited statement shows it" not in prompt
    # the only single-statement allowance is a change statement holding both sides of a before/after
    assert (
        "A comparison between before and after requires both supporting labels unless one change "
        "statement contains both sides." in prompt
    )


def test_the_prompt_requires_holdings_to_be_named_by_ticker():
    prompt = _prompt_text()
    assert "Name holdings. Always name a holding by its ticker" in prompt
    assert 'never refer to it only as "this holding" or "one holding"' in prompt


def test_the_prompt_gives_the_exact_concentration_limitation_sentence():
    prompt = _prompt_text()
    assert (
        '"Concentration here counts positions only; ETF overlap and sector exposure are not '
        'included."' in prompt
    )
    assert "Whenever you mention concentration" in prompt


def test_the_prompt_limits_what_correlations_may_be_said_to_show():
    prompt = _prompt_text()
    assert "Correlations. A correlation describes how daily returns have moved together" in prompt
    assert "It does not show what happens in downturns." in prompt
    for phrase in ("fall together", "amplify losses", "offset each other in downturns", "would do"):
        assert f'"{phrase}"' in prompt


def test_the_prompt_gives_the_exact_data_source_sentence_and_makes_it_last():
    prompt = _prompt_text()
    assert "Make it the last sentence of the explanation:" in prompt
    assert (
        '"The data comes from synthetic demo tickers and synthetic prices, not real market '
        'prices."' in prompt
    )


def test_the_prompt_ends_with_a_check_before_compose_answer():
    prompt = _prompt_text()
    assert "## Before you call compose_answer" in prompt
    assert prompt.rstrip().endswith("every statement is referred to and every label exists.")


def test_the_prompt_requires_both_statements_for_weight_and_risk_contribution_comparisons():
    prompt = _prompt_text()
    # weight and risk contribution are two measures: the general rule covers them, and the first
    # example shows the comparison sentence carrying both labels
    assert "A comparison between two measures requires both supporting labels." in prompt
    example = prompt.split("Risk question.", 1)[1].split('"', 2)[1]
    comparison = example.split(". ", 1)[0]
    assert "[S1]" in comparison
    assert "[S2]" in comparison
    assert (
        "Do not invent ratios or compare the magnitude of changes across different metrics; "
        "present each verified change statement instead." in prompt
    )


def test_the_comparison_rules_live_in_the_single_claims_bullet():
    prompt = _prompt_text()
    assert "- Comparing measures." not in prompt
    assert "- Evidence for claims." not in prompt
    bullet = prompt.split("- Claims need statements.", 1)[1].split("- Category choices.", 1)[0]
    assert "A comparison between two measures requires both supporting labels." in bullet
    assert "Cite every supporting statement in that sentence" in bullet
    assert "present each verified change statement instead." in bullet


def test_the_quantity_in_words_rule_covers_analytical_claims_whatever_the_phrasing():
    prompt = _prompt_text()
    # any phrasing: the rule is about what a word says, not a list of words
    assert "and no word that says how big, how strong or how fast something is" in prompt
    assert (
        'Quoting the user\'s own request ("sell half") and naming accepted input formats in a '
        "clarification are allowed." in prompt
    )
    assert (
        "If a result seems to need more than that, cite the statement and stop: the app shows the "
        "amount." in prompt
    )


def test_the_claims_bullet_requires_support_for_the_same_subject_and_scenario():
    prompt = _prompt_text()
    assert "- Claims need statements. Write one result per sentence." in prompt
    assert "matching the subject and scenario of each claim" in prompt
    assert (
        "General metric definitions, capability descriptions, assumptions, limitations, refusals "
        "and clarifications need no label." in prompt
    )
    assert "A label alone is insufficient: its statement must support the claim." in prompt
    assert "a ranking claim needs evidence establishing that ranking" in prompt


def test_the_category_choice_must_be_stated_in_the_first_sentence():
    prompt = _prompt_text()
    assert "- Category choices. When the user asked for a category" in prompt
    assert "the first sentence of the explanation must say so" in prompt
    assert 'for example "I used SPY as the S&P 500 ETF."' in prompt
    assert "Name the ticker you actually used and the category the user named." in prompt


def test_the_concentration_disclosure_is_also_triggered_by_cited_weight_statements():
    prompt = _prompt_text()
    assert (
        "Include it also whenever you cite a statement about a weight, the largest position "
        "weight, the top-3 combined weight, HHI or the effective number of positions" in prompt
    )
    assert (
        "whenever your explanation uses the words concentrated, largest, dominant or dominates."
        in prompt
    )


def test_the_quantity_rule_is_one_paragraph_with_example_words_not_an_exclusive_vocabulary():
    prompt = _prompt_text()
    rule = (
        "Quantities in words are figures too: no fractions, proportions, multiples or sizes "
        '("two-thirds", "double", "a majority", "most of"), and no word that says how big, how '
        "strong or how fast something is. Describe a result by direction, sign or rank, with "
        "normal grammatical forms allowed. Examples: higher, lower, larger, smaller, rose, fell, "
        "unchanged, increased, decreased, improved, worsened, positive, negative, largest, "
        "smallest. If a result seems to need more than that, cite the statement and stop: the "
        'app shows the amount. Quoting the user\'s own request ("sell half") and naming accepted '
        "input formats in a clarification are allowed."
    )
    assert rule in prompt
    assert prompt.count("Quantities in words are figures too") == 1
    assert prompt.index(rule) < prompt.index("Use the values you can see only")
    assert "only these words" not in prompt
    assert "Use direction or rank and let the cited statements show the amount." not in prompt


def test_interpretations_stay_within_the_cited_evidence_inside_the_claims_bullet():
    prompt = _prompt_text()
    bullet = prompt.split("- Claims need statements.", 1)[1].split("- Category choices.", 1)[0]
    assert (
        "Keep interpretations within the cited evidence. Do not turn risk contribution into an "
        "additional claim about a holding's own volatility, the cause of a drawdown, or hedge "
        "effectiveness without supporting results." in bullet
    )
    assert (
        "A group claim needs evidence covering that group, and a ranking claim needs evidence "
        "establishing that ranking." in bullet
    )
    # describing a negative risk contribution as offsetting stays allowed, in its own bullet
    assert "- A negative risk contribution is a holding that offsets the others" in prompt


def test_the_claims_bullet_is_the_approved_text():
    prompt = _prompt_text()
    assert (
        "- Claims need statements. Write one result per sentence. Cite every supporting statement "
        "in that sentence, matching the subject and scenario of each claim. A comparison between "
        "two measures requires both supporting labels. A comparison between before and after "
        "requires both supporting labels unless one change statement contains both sides. Do not "
        "invent ratios or compare the magnitude of changes across different metrics; present each "
        "verified change statement instead. Keep interpretations within the cited evidence. Do "
        "not turn risk contribution into an additional claim about a holding's own volatility, "
        "the cause of a drawdown, or hedge effectiveness without supporting results. A group "
        "claim needs evidence covering that group, and a ranking claim needs evidence "
        "establishing that ranking. A label alone is insufficient: its statement must support "
        "the claim. General metric definitions, capability descriptions, assumptions, "
        "limitations, refusals and clarifications need no label." in prompt
    )


def _examples():
    section = SYSTEM_PROMPT.split("## Examples", 1)[1].split("## When to ask", 1)[0]
    explanations = re.findall(r'^"(.*?)"$', section, re.S | re.M)
    risk, whatif = (" ".join(e.split()) for e in explanations[:2])
    return section, risk, whatif


def test_the_examples_come_before_the_clarification_policy_and_use_placeholder_tickers():
    prompt = _prompt_text()
    assert prompt.index("## Examples") < prompt.index("## When to ask")
    assert prompt.index("## What to say alongside the statements") < prompt.index("## Examples")
    section, _, _ = _examples()
    assert (
        "AAA, BBB and CCC are placeholder tickers: use the user's own tickers and your own "
        "statements." in " ".join(section.split())
    )
    for real in (".DEMO", "SPY", "QQQ", "TSLA"):
        assert real not in section


def test_the_examples_state_the_facts_they_assume_and_do_not_generalize_them():
    section = " ".join(_examples()[0].split())
    assert (
        "Assume the statements show that AAA's risk contribution exceeds its weight and that "
        "BBB's risk contribution is negative." in section
    )
    assert (
        "Assume the changes show that AAA's weight fell, CCC's weight rose, annualized volatility "
        "fell and total return fell. These directions belong to the example: they do not apply to "
        "every trade, so write only the direction your own statements show." in section
    )


def test_the_what_if_example_reports_each_change_in_its_own_sentence():
    _, _, whatif = _examples()
    for sentence in (
        "[S1] shows AAA's weight fell.",
        "[S2] shows CCC's weight rose.",
        "[S3] shows annualized volatility fell.",
        "[S4] shows total return fell.",
    ):
        assert sentence in whatif
    assert whatif.startswith("I used CCC as the broad market index fund.")


def test_both_examples_carry_the_required_sentences_and_end_with_the_data_source():
    _, risk, whatif = _examples()
    concentration = (
        "Concentration here counts positions only; ETF overlap and sector exposure are not "
        "included."
    )
    assumptions = (
        "This is a hypothetical analysis of today's weights, held constant and rebalanced daily "
        "over the stated window, with no fees, taxes or slippage."
    )
    source = (
        "The data comes from synthetic demo tickers and synthetic prices, not real market prices."
    )
    for example in (risk, whatif):
        assert concentration in example
        assert assumptions in example
        assert "Past results do not predict future results." in example
        assert example.endswith(source)
        assert example.index(assumptions) < example.index("Past results do not predict")
    assert "Taxes matter in a real sale." in whatif
    assert "Taxes matter in a real sale." not in risk


def test_the_examples_show_how_the_observed_failures_are_rewritten():
    section = " ".join(_examples()[0].split())
    assert "Instead of | write" in section
    assert (
        '"AAA\'s risk contribution is much higher than its weight, meaning it swings more." | '
        '"AAA\'s risk contribution [S2] is higher than its weight [S1]."' in section
    )
    assert (
        '"Total return would fall modestly, reflecting AAA\'s higher recent returns." | '
        '"[S4] shows total return fell."' in section
    )
    assert (
        '"BBB\'s hedging effect is small." | "[S3] shows BBB\'s risk contribution is negative."'
        in section
    )


def test_the_assumptions_sentence_is_exact_and_comes_before_the_data_source_sentence():
    prompt = _prompt_text()
    bullet = (
        "- Assumptions sentence. Whenever you cite a statement from analyze_portfolio_risk, "
        "compare_with_benchmark or simulate_reallocation, include this sentence in the "
        "explanation, before the data-source sentence: "
        "\"This is a hypothetical analysis of today's weights, held constant and rebalanced daily "
        'over the stated window, with no fees, taxes or slippage."'
    )
    assert bullet in prompt
    source = "- Data source. Whenever a tool result's context names its data source"
    assert prompt.index(source) < prompt.index(bullet) < prompt.index("- Keep it short:")
    # The data-source sentence stays the last sentence of the explanation.
    assert "Make it the last sentence of the explanation:" in prompt


def test_the_final_check_covers_assumptions_evidence_and_degree_wording():
    final = " ".join(SYSTEM_PROMPT.split("## Before you call compose_answer", 1)[1].split())
    added = (
        "Check that the assumptions sentence is present when required, that interpretations stay "
        "within the cited evidence, and that no degree or intensity wording sizes a result."
    )
    assert added in final
    earlier = "a clarifying question requests only one piece of information"
    assert final.index(earlier) < final.index(added)
    assert final.rstrip().endswith("every statement is referred to and every label exists.")


# Task 5.4, prompt 5.4-v9: the Sonnet 5.5 run of 5.4-v8 (case 1) ranked a risk contribution
# ("also the largest") while citing only some holdings' risk contributions.
def test_a_rank_word_needs_statements_that_establish_the_rank_inside_the_claims_bullet():
    claims = _prompt_text().split("- Claims need statements.", 1)[1]
    bullet = claims.split("- Category choices.", 1)[0]
    assert (
        "A rank word about a holding (largest, smallest, highest, lowest, top, dominates) needs "
        "statements that show the rank. No statement ranks risk contributions: to rank a "
        "holding's risk contribution, cite the risk contribution statement of every holding in "
        "the result in that sentence. To rank a weight, cite every holding's weight statement, or "
        "the largest position weight statement together with that holding's weight statement. "
        "Without those statements, cite the holding's own statement and leave out the rank word."
        in bullet
    )


def test_the_examples_show_an_unsupported_ranking_rewritten_without_the_rank_word():
    section = " ".join(_examples()[0].split())
    assert "only holdings" not in section
    assert (
        '"AAA\'s risk contribution is also the largest [S2]." | "[S2] shows AAA\'s risk '
        'contribution."' in section
    )


def test_the_final_check_names_rank_words():
    final = " ".join(SYSTEM_PROMPT.split("## Before you call compose_answer", 1)[1].split())
    assert (
        "comparisons cite every supporting statement; rank words cite statements that establish "
        "the rank; category choices are stated in the first sentence" in final
    )


def test_the_final_check_names_evidence_category_and_one_piece_of_information():
    prompt = _prompt_text()
    final = prompt.split("## Before you call compose_answer", 1)[1]
    for phrase in (
        "Read your explanation once more.",
        "analytical quantities appear only in statements, including quantities expressed in words",
        "each result claim cites supporting statements for the correct subject and scenario",
        "comparisons cite every supporting statement",
        "category choices are stated in the first sentence",
        "the concentration disclosure is present when required by the concentration bullet",
        "the synthetic-data sentence is last when required",
        "a clarifying question requests only one piece of information",
    ):
        assert phrase in " ".join(final.split()), phrase
