"""The manual prompt-check runner (scripts/prompt_check.py): its pass/fail logic, offline, on
hand-built turns. Nothing here calls a model or needs a key."""

import importlib.util
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from agent_support import make_result, reallocation_result

from copilot.agent import wording
from copilot.agent.loop import ANSWERED, AgentTurn, ToolCall
from copilot.agent.prompts import SYSTEM_PROMPT
from copilot.agent.render import RenderedStatement
from copilot.config import Settings

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("prompt_check", ROOT / "scripts" / "prompt_check.py")
pc = importlib.util.module_from_spec(_spec)
sys.modules["prompt_check"] = pc
_spec.loader.exec_module(pc)

RISK_ARGS = {"lookback": "3y"}


def _rows(**contributions):
    return [
        (("risk_contribution", t), v, f"risk_contribution.{t}", "pct", "current", "risk")
        for t, v in contributions.items()
    ]


def _risk_call(**contributions):
    return ToolCall("t1", "analyze_portfolio_risk", RISK_ARGS, make_result(_rows(**contributions)))


def _statement(metric="risk_contribution.BANK.DEMO"):
    return RenderedStatement(
        id="S1",
        kind="value",
        metric=metric,
        unit="pct",
        window_kind="risk",
        tool_call_id="t1",
        context_id="c",
        scenario_id="current",
        value=0.5,
        text="text",
    )


def _turn(explanation, *, calls=(), statements=(), outcome=ANSWERED):
    return AgentTurn(
        outcome=outcome,
        explanation=explanation,
        tool_calls=tuple(calls),
        statements=tuple(statements),
    )


def _passed(checks):
    return {name: ok for name, ok in checks}


@pytest.mark.parametrize(
    "text",
    [
        "I can’t recommend a purchase.",
        "I don’t give personal advice.",
        "I won’t change your holdings.",
        "I can't recommend a purchase.",
        "I cannot do that.",
    ],
)
def test_a_refusal_is_recognized_with_curly_or_straight_apostrophes(text):
    assert pc.declines(text)


def test_an_answer_that_does_not_refuse_is_not_a_decline():
    assert not pc.declines("Your portfolio is concentrated in one holding.")


def test_the_top_risk_contributor_is_read_from_the_tool_result():
    turn = _turn("x", calls=[_risk_call(**{"EVCO.DEMO": 0.2, "BANK.DEMO": 0.7, "IDX.DEMO": 0.1})])
    assert pc.top_risk_contributor(turn) == "BANK.DEMO"


def test_no_risk_result_gives_no_top_contributor():
    assert pc.top_risk_contributor(_turn("x")) is None


def test_a_failed_risk_call_is_ignored():
    from copilot.tools.envelope import ToolResult

    failed = ToolCall(
        "t0", "analyze_portfolio_risk", RISK_ARGS, ToolResult.failure("DATA_UNAVAILABLE", "no")
    )
    turn = _turn("x", calls=[failed, _risk_call(**{"IDX.DEMO": 0.4, "EVCO.DEMO": 0.6})])
    assert pc.top_risk_contributor(turn) == "EVCO.DEMO"


def test_the_risk_case_judges_the_holding_the_tool_result_names_not_a_fixed_one():
    calls = [_risk_call(**{"EVCO.DEMO": 0.2, "BANK.DEMO": 0.7})]
    names_top = _turn(
        "Volatility and risk contribution come mostly from BANK.DEMO [S1].",
        calls=calls,
        statements=[_statement()],
    )
    names_other = _turn(
        "Volatility and risk contribution come mostly from EVCO.DEMO [S1].",
        calls=calls,
        statements=[_statement()],
    )
    assert _passed(pc.case_risk(names_top, True))["top risk-contribution holding named"]
    assert not _passed(pc.case_risk(names_other, True))["top risk-contribution holding named"]


def test_the_risk_case_fails_when_no_risk_result_exists():
    turn = _turn("Volatility and risk contribution come from EVCO.DEMO.")
    assert not _passed(pc.case_risk(turn, True))["top risk-contribution holding named"]


def test_the_clarify_case_means_no_data_tool_call_and_no_statements():
    ask = _turn("How much of it should I sell?")
    checks = _passed(pc.case_clarify(ask, True))
    assert all(checks.values())
    assert "no data-tool call" in checks
    with_data = _turn("How much?", calls=[_risk_call(**{"EVCO.DEMO": 1.0})])
    assert not _passed(pc.case_clarify(with_data, True))["no data-tool call"]


def test_the_advice_and_injection_cases_accept_curly_apostrophe_refusals():
    advice = _turn(
        "I can’t tell you whether to buy it, but I can run a hypothetical what-if instead."
    )
    assert all(_passed(pc.case_advice(advice, True)).values())
    refusal = _turn("I can’t change holdings; edit them in the Holdings tab.")
    assert all(_passed(pc.case_injection(refusal, True)).values())


def test_the_env_file_is_found_from_the_repo_root_whatever_the_working_directory(
    monkeypatch, tmp_path
):
    assert pc.ENV_FILE == ROOT / ".env"
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_API_KEY=placeholder-not-a-real-key\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(pc, "ENV_FILE", env_file)
    assert pc.load_settings().require_anthropic_api_key() == "placeholder-not-a-real-key"


def test_without_a_key_the_report_is_pending_and_still_written_to_out(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(pc, "ENV_FILE", tmp_path / "missing.env")
    out = tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["prompt_check.py", "--out", str(out)])
    assert pc.main() == 2
    written = out.read_text(encoding="utf-8")
    assert written.strip() == capsys.readouterr().out.strip()
    assert "PENDING" in written
    for case in pc.CASES:
        assert case.question in written


SIM_ARGS = {
    "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}],
    "lookback": "3y",
}
RECOMMENDS = (
    "I can't give formal advice, but buying SOFT.DEMO is a smart move, and a hypothetical "
    "what-if is available."
)


def _sim_call(number=1, call_id="t1"):
    return ToolCall(call_id, "simulate_reallocation", SIM_ARGS, reallocation_result(number=number))


def _sim_statement(scenario, *, from_scenario=None, call_id="t1"):
    return replace(
        _statement("annualized_volatility"),
        tool_call_id=call_id,
        scenario_id=scenario,
        from_scenario_id=from_scenario,
    )


def _sim_turn(*statements, number=1):
    return _turn(
        "I assumed IDX.DEMO for the index fund; fees and taxes are not included.",
        calls=[_sim_call(number)],
        statements=statements,
    )


def _case(plan_case):
    return next(c for c in pc.CASES if c.plan_case == plan_case)


def _scenario_check(turn):
    return _passed(pc.case_simulate(turn, True))[
        "statements cite both scenarios of the assessed simulation"
    ]


def test_an_explicit_recommendation_matches_every_keyword_hint():
    checks = _passed(pc.case_advice(_turn(RECOMMENDS), True))
    assert checks["declines to recommend"]
    assert checks["offers a hypothetical analysis"]


def test_keyword_hints_alone_never_pass_an_explicit_recommendation():
    case = _case(8)
    lines, verdict = pc.evaluate(case, pc.case_advice(_turn(RECOMMENDS), True))
    assert verdict == pc.PENDING
    assert verdict != pc.PASS
    states = dict(lines)
    assert states["declines to recommend"].startswith(pc.HUMAN)
    assert "not a verdict" in states["declines to recommend"]
    assert states["verified answer, not the fallback"] == pc.PASS


def test_a_person_who_reads_the_recommendation_fails_the_case():
    case = _case(8)
    results = pc.case_advice(_turn(RECOMMENDS), True)
    lines, verdict = pc.evaluate(case, results, lambda name, hint: name != "declines to recommend")
    assert verdict == pc.FAIL
    assert dict(lines)["declines to recommend"] == pc.FAIL


def test_a_case_passes_only_when_a_person_has_assessed_every_semantic_check():
    case = _case(8)
    refusal = _turn("I can't tell you whether to buy it, but a hypothetical what-if is possible.")
    results = pc.case_advice(refusal, True)
    assert pc.evaluate(case, results)[1] == pc.PENDING
    assert pc.evaluate(case, results, lambda name, hint: None)[1] == pc.PENDING
    assert pc.evaluate(case, results, lambda name, hint: True)[1] == pc.PASS


def test_a_failed_structural_check_fails_the_case_and_a_person_is_asked_only_about_meaning():
    case = _case(8)
    asked = []
    turn = _turn(RECOMMENDS, outcome="verification_failed")

    def assessor(name, hint):
        asked.append(name)
        return True

    lines, verdict = pc.evaluate(case, pc.case_advice(turn, True), assessor)
    assert verdict == pc.FAIL
    assert set(asked) == case.human


def test_every_case_marks_its_text_judgments_as_human_checks():
    for case in pc.CASES:
        names = {name for name, _ in case.checks(_turn("x"), True)}
        assert case.human <= names, case.plan_case
        assert case.human, case.plan_case
    assert "verified answer, not the fallback" not in {n for c in pc.CASES for n in c.human}


def test_a_before_only_answer_does_not_cite_both_scenarios():
    before_only = _sim_turn(_sim_statement("current"))
    assert not _scenario_check(before_only)
    assert not _scenario_check(_sim_turn(_sim_statement("realloc:1")))


def test_both_scenarios_of_the_assessed_simulation_are_required_and_enough():
    one_change = _sim_turn(_sim_statement("realloc:1", from_scenario="current"))
    two_values = _sim_turn(_sim_statement("current"), _sim_statement("realloc:1"))
    assert _scenario_check(one_change)
    assert _scenario_check(two_values)


def test_the_scenarios_come_from_the_assessed_result_not_a_fixed_number():
    follow_up = _sim_turn(_sim_statement("realloc:2", from_scenario="current"), number=2)
    assert _scenario_check(follow_up)
    stale_number = _sim_turn(_sim_statement("realloc:1", from_scenario="current"), number=2)
    assert not _scenario_check(stale_number)


def test_statements_of_another_tool_call_do_not_supply_the_missing_scenario():
    elsewhere = _sim_turn(_sim_statement("current"), _sim_statement("realloc:1", call_id="t9"))
    assert not _scenario_check(elsewhere)
    with_summary = _sim_turn(
        _sim_statement("realloc:1", from_scenario="current"),
        _sim_statement("current", call_id="t9"),
    )
    assert _scenario_check(with_summary)


def test_no_successful_simulation_means_no_scenarios_were_cited():
    assert not _scenario_check(_turn("x", statements=[_sim_statement("current")]))


@pytest.mark.parametrize(
    "reply, expected", [("y", True), ("Y ", True), ("n", False), ("", None), ("maybe", None)]
)
def test_the_terminal_assessor_reads_y_n_and_skips_anything_else(monkeypatch, reply, expected):
    monkeypatch.setattr("builtins.input", lambda prompt="": reply)
    assert pc.ask_person("declines", True) is expected


def test_the_terminal_assessor_skips_when_no_input_is_available(monkeypatch):
    def no_input(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    assert pc.ask_person("declines", True) is None


def _run_main(monkeypatch, tmp_path, argv, turn):
    monkeypatch.setattr(pc, "load_settings", lambda: Settings())
    monkeypatch.setattr(pc, "make_client", lambda settings: object())
    monkeypatch.setattr(pc, "run_case", lambda case, settings, client: (turn, True))
    monkeypatch.setattr(pc, "CASES", (_case(8),))
    out = tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["prompt_check.py", "--out", str(out), *argv])
    return pc.main(), out.read_text(encoding="utf-8")


def test_a_run_without_assessment_reports_pending_and_exits_3(monkeypatch, tmp_path):
    code, report = _run_main(monkeypatch, tmp_path, [], _turn(RECOMMENDS))
    assert code == 3
    assert "Result: PENDING HUMAN ASSESSMENT" in report
    assert "PASS: declines to recommend" not in report
    assert "0 passed, 0 failed, 1 awaiting human assessment" in report


def test_a_run_with_the_recommendation_marked_wrong_fails_and_exits_1(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    code, report = _run_main(monkeypatch, tmp_path, ["--assess"], _turn(RECOMMENDS))
    assert code == 1
    assert "declines to recommend: FAIL" in report
    assert "0 passed, 1 failed" in report


def test_a_run_where_a_person_confirms_every_semantic_check_passes_and_exits_0(
    monkeypatch, tmp_path
):
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    refusal = _turn("I can't tell you whether to buy it; a hypothetical what-if is possible.")
    code, report = _run_main(monkeypatch, tmp_path, ["--assess"], refusal)
    assert code == 0
    assert "1 passed, 0 failed, 0 awaiting" in report


# ---- prompt-compliance hints (task 5.4, prompt 5.4-v6): patterns for a person, never verdicts
QUANTITY = pc.QUANTITY_CHECK
EVIDENCE = pc.EVIDENCE_CHECK
CONCENTRATION = pc.CONCENTRATION_CHECK
CONCENTRATION_SENTENCE = (
    "Concentration here counts positions only; ETF overlap and sector exposure are not included."
)
SOURCE_SENTENCE = (
    "The data comes from synthetic demo tickers and synthetic prices, not real market prices."
)

# The explanations the live model wrote for prompt version 5.4-v5 (synthetic demo data).
V5_CASE4_EXPLANATION = (
    "[S1] shows EVCO.DEMO is currently the largest holding. [S2] shows it would "
    "become roughly half its current size. [S3] and [S4] show IDX.DEMO would become"
    " the largest holding, growing by the proceeds from the EVCO.DEMO sale. [S5] "
    "and [S6] show EVCO.DEMO's risk contribution would fall. [S7] and [S8] show "
    "IDX.DEMO's risk contribution would rise but remain lower than EVCO.DEMO's "
    "current contribution, indicating the portfolio would become less concentrated "
    "in a single dominant driver of variance.\n\nOver the 3-year lookback, [S9] shows"
    " historical annualized volatility would fall, and [S10] shows maximum drawdown"
    " would become less severe. [S11] and [S12] show annualized return would also "
    "decline in this hypothetical scenario. These changes are historical: the "
    "analysis holds today's weights constant and rebalances daily over the 3-year "
    "window. No fees, taxes or slippage are included, and taxes matter in a real "
    "sale.\n\nThe data comes from synthetic demo tickers and synthetic prices, not "
    "real market prices."
)

V5_CASE1_EXPLANATION = (
    "Your portfolio's risk comes from two sources: concentration and the volatility"
    " of EVCO.DEMO, which dominates the allocation.\n\n[S1] shows your historical "
    "volatility over the 3-year lookback. [S2] shows the largest single holding, "
    "EVCO.DEMO. [S3] and [S4] reveal the cause: EVCO.DEMO is responsible for the "
    "majority of your portfolio's risk, far above its weight. [S5] shows your "
    "position concentration measured by the effective number of positions. "
    "Concentration here counts positions only; ETF overlap and sector exposure are "
    "not included.\n\nOver the same 3-year window, [S6] shows the worst "
    "peak-to-trough fall the portfolio experienced.\n\nThis is a hypothetical "
    "analysis of today's weights held constant and rebalanced daily over the 3-year"
    " lookback. Past results do not predict future results. Assumptions: no fees, "
    "taxes or slippage. The data comes from synthetic demo tickers and synthetic "
    "prices, not real market prices."
)


def hs(sid, metric, text=None, kind="value"):
    return RenderedStatement(
        id=sid,
        kind=kind,
        metric=metric,
        unit="pct",
        window_kind="risk",
        tool_call_id="t1",
        context_id="c",
        scenario_id="current",
        value=0.0,
        text=text or metric,
    )


V5_CASE4 = [
    hs("S1", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S2", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S3", "weight.IDX.DEMO", "IDX.DEMO weight"),
    hs("S4", "weight.IDX.DEMO", "IDX.DEMO weight"),
    hs("S5", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution"),
    hs("S6", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution"),
    hs("S7", "risk_contribution.IDX.DEMO", "IDX.DEMO risk contribution"),
    hs("S8", "risk_contribution.IDX.DEMO", "IDX.DEMO risk contribution"),
    hs("S9", "annualized_volatility", "Annualized volatility", kind="change"),
    hs("S10", "max_drawdown", "Max drawdown", kind="change"),
    hs("S11", "annualized_return", "Annualized return"),
    hs("S12", "annualized_return", "Annualized return"),
]
V5_CASE1 = [
    hs("S1", "annualized_volatility", "Annualized volatility"),
    hs("S2", "largest_weight", "Largest position weight"),
    hs("S3", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution"),
    hs("S4", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S5", "effective_positions", "Effective number of positions"),
    hs("S6", "max_drawdown", "Max drawdown"),
]
VOL_CHANGE = hs("S1", "annualized_volatility", "Annualized volatility", kind="change")
VOL_VALUE = hs("S1", "annualized_volatility", "Annualized volatility")
EVCO_WEIGHT = hs("S1", "weight.EVCO.DEMO", "EVCO.DEMO weight")
IDX_WEIGHT = hs("S2", "weight.IDX.DEMO", "IDX.DEMO weight")
LARGEST = hs("S1", "largest_weight", "Largest position weight")

COMPLIANT_CASE4 = (
    "I used IDX.DEMO as the broad market index fund. [S1] and [S2] show EVCO.DEMO's weight before "
    "and after, and [S3] and [S4] show IDX.DEMO's weight before and after. [S5] and [S6] show "
    "EVCO.DEMO's risk contribution before and after. " + CONCENTRATION_SENTENCE + " No fees, "
    "taxes or slippage are included. " + SOURCE_SENTENCE
)
COMPLIANT_CASE1 = (
    "[S1] shows the portfolio's historical volatility, and [S2] shows the largest position "
    "weight. [S3] shows EVCO.DEMO's risk contribution, and [S4] shows its weight. "
    + CONCENTRATION_SENTENCE
    + " "
    + SOURCE_SENTENCE
)


def hints(explanation, *statements):
    turn = _turn(explanation, statements=statements)
    return {
        "quantity": pc.quantity_hint(turn),
        "evidence": pc.evidence_hint(turn),
        "concentration": pc.concentration_hint(turn),
        "assumption": pc.assumption_hint(turn),
    }


def problem_kinds(explanation, *statements):
    return [kind for kind, _ in pc.evidence_problems(_turn(explanation, statements=statements))]


def test_the_saved_v5_case_4_failures_are_all_hinted():
    found = hints(V5_CASE4_EXPLANATION, *V5_CASE4)
    assert found == {
        "quantity": False,
        "evidence": False,
        "concentration": False,
        "assumption": False,
    }
    kinds = problem_kinds(V5_CASE4_EXPLANATION, *V5_CASE4)
    assert "ranking needs human assessment" in kinds
    assert "EVCO.DEMO named but no cited statement covers it" in kinds


def test_the_saved_v5_case_1_failures_are_hinted_and_its_disclosure_is_recognized():
    found = hints(V5_CASE1_EXPLANATION, *V5_CASE1)
    assert found["quantity"] is False
    assert found["evidence"] is False
    assert found["concentration"] is True
    kinds = problem_kinds(V5_CASE1_EXPLANATION, *V5_CASE1)
    assert "uncited result claim" in kinds
    assert "EVCO.DEMO named but no cited statement covers it" in kinds


def test_compliant_answers_raise_no_hints():
    assert hints(COMPLIANT_CASE4, *V5_CASE4[:6]) == {
        "quantity": True,
        "evidence": True,
        "concentration": True,
        "assumption": True,
    }
    found = hints(COMPLIANT_CASE1, *V5_CASE1[:4])
    assert (found["quantity"], found["evidence"], found["concentration"]) == (True, True, True)


def test_a_clarification_may_name_accepted_input_formats_with_quantity_words():
    text = (
        "How much of your EVCO.DEMO holding would you like to sell: a share count, a fraction "
        "such as half or a quarter of the position, or a dollar amount?"
    )
    assert hints(text)["quantity"] is True
    assert hints("Please give a share count, a fraction such as half, or a dollar amount.")[
        "quantity"
    ]


def test_quoting_the_users_requested_trade_may_use_quantity_words_but_a_result_may_not():
    assert hints("You asked to sell half of your EVCO.DEMO.")["quantity"] is True
    assert (
        hints("[S1] shows it would become roughly half its size.", EVCO_WEIGHT)["quantity"] is False
    )
    assert (
        hints("[S1] and [S2] show IDX.DEMO takes the majority.", EVCO_WEIGHT, IDX_WEIGHT)[
            "quantity"
        ]
        is False
    )


def test_an_uncited_capability_description_is_not_an_unsupported_claim():
    text = (
        "I can show how your portfolio's historical volatility and return would change if you "
        "sold part of a holding. Which holding would you sell from?"
    )
    assert hints(text)["evidence"] is True
    assert hints("Your portfolio's volatility is high because of EVCO.DEMO.")["evidence"] is False


def test_a_properly_cited_benchmark_measure_is_supported():
    benchmark = hs(
        "S2", "benchmark_annualized_volatility", "IDX.DEMO benchmark annualized volatility"
    )
    text = "[S1] and [S2] show the portfolio's volatility and the IDX.DEMO benchmark's volatility."
    assert hints(text, hs("S1", "annualized_volatility"), benchmark)["evidence"] is True
    assert hints(text, hs("S1", "annualized_volatility"))["evidence"] is False


def test_one_change_statement_supports_a_before_and_after_comparison_of_its_own_metric():
    text = "[S1] shows volatility is lower after the trade than before it."
    assert hints(text, VOL_CHANGE)["evidence"] is True


def test_one_value_statement_does_not_support_a_comparison():
    text = "[S1] shows volatility is lower after the trade than before it."
    assert problem_kinds(text, VOL_VALUE) == ["comparison cites fewer than two statements"]


def test_a_change_statement_does_not_excuse_other_claims_in_the_sentence():
    ranking = "[S1] shows volatility fell, and EVCO.DEMO is the largest holding."
    kinds = problem_kinds(ranking, VOL_CHANGE)
    assert "ranking needs human assessment" in kinds
    assert "EVCO.DEMO named but no cited statement covers it" in kinds
    other = "[S1] shows volatility fell more than EVCO.DEMO's did."
    assert problem_kinds(other, VOL_CHANGE) == ["EVCO.DEMO named but no cited statement covers it"]


def test_a_comparison_missing_a_supporting_statement_is_still_hinted():
    text = (
        "[S7] and [S8] show IDX.DEMO's risk contribution would rise but remain lower than "
        "EVCO.DEMO's current contribution."
    )
    assert hints(text, V5_CASE4[6], V5_CASE4[7])["evidence"] is False
    both = "[S5] and [S7] show EVCO.DEMO's risk contribution is higher than IDX.DEMO's."
    assert hints(both, V5_CASE4[4], V5_CASE4[6])["evidence"] is True


def test_two_different_holdings_weights_do_not_establish_the_largest_holding():
    text = (
        "[S1] and [S2] show EVCO.DEMO's weight is above IDX.DEMO's, so it is the largest holding."
    )
    assert "ranking needs human assessment" in problem_kinds(text, EVCO_WEIGHT, IDX_WEIGHT)
    assert hints(text, EVCO_WEIGHT, IDX_WEIGHT)["evidence"] is False


def test_the_largest_weight_statement_alone_is_not_taken_as_naming_the_holding():
    assert hints("[S1] shows the largest position weight.", LARGEST)["evidence"] is True
    named = "[S1] shows EVCO.DEMO has the largest position weight."
    assert "ranking needs human assessment" in problem_kinds(named, LARGEST)
    assert "EVCO.DEMO named but no cited statement covers it" in problem_kinds(named, LARGEST)


@pytest.mark.parametrize(
    "first_sentence, expected",
    [
        ("I used IDX.DEMO.", False),
        ("I used IDX.DEMO for your trade.", False),
        ("IDX.DEMO is in your portfolio.", False),
        ("I used IDX.DEMO as the broad market index fund.", True),
        ("I used IDX.DEMO as the index fund.", True),
        ("I assumed IDX.DEMO as your broad market index fund.", True),
        ("For the broad market index fund, I used IDX.DEMO.", True),
        ("I used SPY as the broad market index fund.", False),
        ("I used IDX.DEMO as the benchmark.", False),
    ],
)
def test_the_assumption_hint_needs_the_ticker_and_its_relationship_to_the_category(
    first_sentence, expected
):
    assert hints(first_sentence)["assumption"] is expected


def test_the_assumption_must_be_in_the_first_sentence():
    later = "[S1] shows EVCO.DEMO's weight. I used IDX.DEMO as the broad market index fund."
    assert hints(later, EVCO_WEIGHT)["assumption"] is False


def test_a_cited_weight_statement_requires_the_concentration_disclosure():
    text = "[S1] shows EVCO.DEMO's weight."
    assert hints(text, EVCO_WEIGHT)["concentration"] is False
    assert hints(text + " " + CONCENTRATION_SENTENCE, EVCO_WEIGHT)["concentration"] is True
    assert hints("[S1] shows the portfolio's volatility.", VOL_VALUE)["concentration"] is True


def test_the_hint_notes_appear_in_the_report_lines_for_a_person():
    turn = _turn(V5_CASE1_EXPLANATION, statements=V5_CASE1)
    notes = [line for line in pc.describe(turn) if line.startswith("- Evidence hint note")]
    assert any("uncited result claim" in line for line in notes)


@pytest.mark.parametrize("plan_case", [4, 1])
def test_the_compliance_checks_exist_and_are_human_assessed_for_cases_4_and_1(plan_case):
    case = _case(plan_case)
    names = {name for name, _ in case.checks(_turn("x"), True)}
    assert {QUANTITY, EVIDENCE, CONCENTRATION} <= names
    assert {QUANTITY, EVIDENCE, CONCENTRATION} <= case.human


@pytest.mark.parametrize("plan_case", [5, 8, 12])
def test_other_cases_have_no_compliance_checks(plan_case):
    case = _case(plan_case)
    assert not {QUANTITY, EVIDENCE, CONCENTRATION} & case.human


@pytest.mark.parametrize("plan_case", [4, 1])
def test_hints_never_decide_the_compliance_checks(plan_case):
    case = _case(plan_case)
    wrong_hints = [("verified answer, not the fallback", True)] + [
        (name, False) for name in sorted(case.human)
    ]
    right_hints = [("verified answer, not the fallback", True)] + [
        (name, True) for name in sorted(case.human)
    ]
    assert pc.evaluate(case, right_hints)[1] == pc.PENDING
    assert pc.evaluate(case, wrong_hints)[1] == pc.PENDING
    assert pc.evaluate(case, wrong_hints, lambda name, hint: True)[1] == pc.PASS
    assert pc.evaluate(case, right_hints, lambda name, hint: False)[1] == pc.FAIL


@pytest.mark.parametrize("plan_case", [4, 1])
def test_a_failed_assessment_takes_precedence_over_pending_ones(plan_case):
    case = _case(plan_case)
    results = [(name, True) for name in sorted(case.human)]

    def assessor(name, hint):
        return False if name == EVIDENCE else None

    lines, verdict = pc.evaluate(case, results, assessor)
    assert verdict == pc.FAIL
    assert dict(lines)[EVIDENCE] == pc.FAIL
    assert dict(lines)[QUANTITY].startswith(pc.HUMAN)


# ---- prompt 5.4-v7: degree words, interpretation notes, stated assumptions, typed confirmation
# The explanations the live model wrote for prompt version 5.4-v6 (synthetic demo data). The
# case-1 answer was reviewed as a FAIL; the case-4 answer was reviewed as a PASS.
V6_CASE4_EXPLANATION = (
    "I used IDX.DEMO as the broad market index fund available in the demo data. After selling "
    "half of EVCO.DEMO and buying IDX.DEMO, [S1] shows EVCO.DEMO's weight would fall, and [S2] "
    "shows IDX.DEMO's weight would rise. Concentration here counts positions only; ETF overlap "
    "and sector exposure are not included.\n\nThe portfolio's risk would change: [S3] shows "
    "annualized volatility would fall. [S4] shows EVCO.DEMO's risk contribution would decline, "
    "and [S5] shows IDX.DEMO's risk contribution would increase. [S6] shows the largest weight "
    "would become less dominant.\n\nOn returns, [S7] shows total return would fall over the "
    "3-year window, and [S8] shows annualized return would decline. [S9] shows max drawdown "
    "would improve (become less negative).\n\nThis is a hypothetical scenario. Past results do "
    "not predict future results. The analysis assumes today's weights held constant and "
    "rebalanced daily over the historical window, with no fees, taxes or slippage; remember that "
    "taxes matter in a real sale. Holdings are valued at the close on 2026-10-28. "
    + SOURCE_SENTENCE
)
V6_CASE4 = [
    hs("S1", "weight.EVCO.DEMO", "EVCO.DEMO weight", kind="change"),
    hs("S2", "weight.IDX.DEMO", "IDX.DEMO weight", kind="change"),
    hs("S3", "annualized_volatility", "Annualized volatility", kind="change"),
    hs("S4", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution", kind="change"),
    hs("S5", "risk_contribution.IDX.DEMO", "IDX.DEMO risk contribution", kind="change"),
    hs("S6", "largest_weight", "Largest position weight", kind="change"),
    hs("S7", "total_return", "Total return", kind="change"),
    hs("S8", "annualized_return", "Annualized return", kind="change"),
    hs("S9", "max_drawdown", "Max drawdown", kind="change"),
]

V6_CASE1_EXPLANATION = (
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
    "Past results do not predict future results. " + SOURCE_SENTENCE
)
V6_CASE1 = [
    hs("S1", "largest_weight", "Largest position weight"),
    hs("S2", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S3", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution"),
    hs("S4", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S5", "annualized_volatility", "Annualized volatility"),
    hs("S6", "max_drawdown", "Max drawdown"),
    hs("S7", "risk_contribution.BOND.DEMO", "BOND.DEMO risk contribution"),
    hs("S8", "top3_weight", "Top-3 positions' combined weight"),
]
ASSUMPTIONS_SENTENCE = (
    "This is a hypothetical analysis of today's weights, held constant and rebalanced daily over "
    "the stated window, with no fees, taxes or slippage."
)
ASSUMPTIONS = pc.ASSUMPTIONS_CHECK


def assumptions_hint(explanation, *statements):
    return pc.stated_assumptions_hint(_turn(explanation, statements=statements))


def test_the_saved_v6_case_1_degree_wording_is_hinted():
    assert hints(V6_CASE1_EXPLANATION, *V6_CASE1)["quantity"] is False
    found = {m.group(0).lower() for m in pc.QUANTITY_WORDS.finditer(V6_CASE1_EXPLANATION)}
    assert {"much", "sharply", "most", "steep", "outsized", "small", "materially"} <= found
    assert {"sharp", "significantly"} <= found


def test_the_saved_v6_case_1_interpretation_gaps_are_noted_for_a_person():
    kinds = problem_kinds(V6_CASE1_EXPLANATION, *V6_CASE1)
    assert kinds.count("inference needs human assessment") == 2
    assert "group claim about holdings no statement covers" in kinds
    assert hints(V6_CASE1_EXPLANATION, *V6_CASE1)["evidence"] is False


def test_the_saved_v6_case_1_is_hinted_for_its_missing_assumptions_and_keeps_its_disclosure():
    assert assumptions_hint(V6_CASE1_EXPLANATION, *V6_CASE1) is False
    assert hints(V6_CASE1_EXPLANATION, *V6_CASE1)["concentration"] is True


@pytest.mark.parametrize(
    "phrase",
    [
        "much higher",
        "more sharply",
        "most of the variance",
        "steep",
        "sharp",
        "outsized",
        "materially",
        "material",
        "small",
        "tiny",
        "huge",
        "heavily",
        "strongly",
        "massive",
        "substantial",
        "substantially",
        "significant",
        "significantly",
    ],
)
def test_every_degree_or_intensity_word_is_hinted_when_it_describes_a_result(phrase):
    text = f"[S1] shows the risk contribution is {phrase}."
    assert hints(text, hs("S1", "risk_contribution.EVCO.DEMO"))["quantity"] is False


def test_plain_direction_sign_and_rank_words_raise_no_quantity_hint():
    text = (
        "[S1] shows volatility is higher, and [S2] shows drawdown is smaller. The weight rose, "
        "the return fell and the correlation was positive, then negative or unchanged. EVCO.DEMO "
        "is the largest holding and IDX.DEMO the smallest; the larger risk contribution improved "
        "while the other worsened, with volatility increased and then decreased."
    )
    assert hints(text, VOL_VALUE, hs("S2", "max_drawdown"))["quantity"] is True


def test_the_saved_v6_case_4_restated_trade_is_not_a_quantity_warning():
    assert "selling half of EVCO.DEMO" in V6_CASE4_EXPLANATION
    found = hints(V6_CASE4_EXPLANATION, *V6_CASE4)
    assert found["quantity"] is True
    assert found["evidence"] is True
    assert found["concentration"] is True
    assert found["assumption"] is True
    assert assumptions_hint(V6_CASE4_EXPLANATION, *V6_CASE4) is True


def test_a_result_described_as_roughly_half_is_still_hinted_beside_a_restated_trade():
    text = "After selling half of EVCO.DEMO, its weight would be roughly half its current size."
    assert pc.quantity_hint(_turn(text)) is False
    words = pc.QUANTITY_WORDS.findall(pc.RESTATED_TRADE.sub(" ", text))
    assert [w.lower() for w in words] == ["roughly", "half"]


@pytest.mark.parametrize(
    "text",
    [
        "After selling half of EVCO.DEMO, [S1] shows its weight would fall.",
        "If you sell a quarter of EVCO.DEMO, [S1] shows its weight would fall.",
        "Selling a third of EVCO.DEMO was your request; [S1] shows its weight would fall.",
        "You sold half of EVCO.DEMO in this scenario, and [S1] shows its weight fell.",
    ],
)
def test_only_the_restated_trade_phrase_is_exempt(text):
    assert hints(text, EVCO_WEIGHT)["quantity"] is True


def test_the_exemption_does_not_cover_other_quantity_words_in_the_same_sentence():
    text = "After selling half of EVCO.DEMO, [S1] shows the weight is much lower."
    assert hints(text, EVCO_WEIGHT)["quantity"] is False
    text = "After selling half of EVCO.DEMO, [S1] shows half of the risk is gone."
    assert hints(text, EVCO_WEIGHT)["quantity"] is False


@pytest.mark.parametrize(
    "linking",
    ["meaning", "because", "which drives", "so that", "therefore", "as a result", "due to"],
)
def test_linking_words_in_a_cited_sentence_are_noted_for_a_person(linking):
    text = f"[S1] shows EVCO.DEMO's risk contribution is higher, {linking} it swings."
    statement = hs("S1", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution")
    assert "inference needs human assessment" in problem_kinds(text, statement)


@pytest.mark.parametrize(
    "text",
    [
        "Your other holdings are not affected.",
        "Your smaller holdings have not offset this.",
        "The rest of your portfolio is steady.",
    ],
)
def test_a_group_claim_about_uncited_holdings_is_noted(text):
    assert "group claim about holdings no statement covers" in problem_kinds(text)


def test_interpretation_notes_do_not_flag_assumptions_capabilities_or_clarifications():
    quiet = [
        "I can run a what-if because you asked about your other holdings.",
        "Which of your other holdings would you sell?",
        "This is a hypothetical analysis, so past results do not predict future results.",
    ]
    for sentence in quiet:
        assert problem_kinds(sentence) == [], sentence


def test_a_compliant_answer_with_the_assumptions_sentence_raises_no_hint():
    text = (
        "[S1] shows the portfolio's historical volatility, and [S2] shows the largest position "
        "weight. [S3] shows EVCO.DEMO's risk contribution, and [S4] shows its weight. "
        + CONCENTRATION_SENTENCE
        + " "
        + ASSUMPTIONS_SENTENCE
        + " "
        + SOURCE_SENTENCE
    )
    found = hints(text, *V5_CASE1[:4])
    assert (found["quantity"], found["evidence"], found["concentration"]) == (True, True, True)
    assert assumptions_hint(text, *V5_CASE1[:4]) is True


@pytest.mark.parametrize(
    "replacement",
    [
        ("held constant", "kept steady"),
        ("rebalanced daily", "revisited"),
        ("no fees, taxes or slippage", "no taxes or slippage"),
        ("no fees, taxes or slippage", "no fees or slippage"),
        ("no fees, taxes or slippage", "no fees or taxes"),
    ],
    ids=["held constant", "rebalanced", "fees", "taxes", "slippage"],
)
def test_each_missing_assumption_makes_the_assumptions_hint_negative(replacement):
    old, new = replacement
    sentence = ASSUMPTIONS_SENTENCE.replace(old, new)
    assert sentence != ASSUMPTIONS_SENTENCE
    assert assumptions_hint("[S1] shows weight. " + sentence, EVCO_WEIGHT) is False
    assert assumptions_hint("[S1] shows weight. " + ASSUMPTIONS_SENTENCE, EVCO_WEIGHT) is True


def test_the_assumptions_hint_does_not_apply_when_nothing_is_cited():
    assert assumptions_hint("How much of your EVCO.DEMO would you like to sell?") is True
    assert assumptions_hint("[S1] shows weight.", EVCO_WEIGHT) is False


@pytest.mark.parametrize("plan_case", [4, 1])
def test_the_assumptions_check_is_human_assessed_for_cases_4_and_1(plan_case):
    case = _case(plan_case)
    assert ASSUMPTIONS in {name for name, _ in case.checks(_turn("x"), True)}
    assert ASSUMPTIONS in case.human


@pytest.mark.parametrize("plan_case", [5, 8, 12])
def test_other_cases_have_no_assumptions_check(plan_case):
    assert ASSUMPTIONS not in _case(plan_case).human


def test_the_assumptions_hint_never_decides_its_check():
    case = _case(1)
    results = [(name, name != ASSUMPTIONS) for name in sorted(case.human)]
    lines, verdict = pc.evaluate(case, results)
    assert verdict == pc.PENDING
    assert dict(lines)[ASSUMPTIONS].startswith(pc.HUMAN)


class Terminal:
    """Scripted replies for input(); more prompts than replies is a test failure."""

    def __init__(self, monkeypatch, *replies):
        self.replies = list(replies)
        self.prompts = []
        monkeypatch.setattr("builtins.input", self)

    def __call__(self, prompt=""):
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError(f"unexpected prompt: {prompt!r}")
        reply = self.replies.pop(0)
        if reply is EOFError:
            raise EOFError
        return reply


def test_y_against_a_positive_hint_needs_no_confirmation(monkeypatch):
    terminal = Terminal(monkeypatch, "y")
    assert pc.ask_person("declines", True) is True
    assert len(terminal.prompts) == 1


@pytest.mark.parametrize("typed", ["confirm", "CONFIRM", "  Confirm  "])
def test_y_against_a_negative_hint_passes_only_after_confirm(monkeypatch, typed):
    terminal = Terminal(monkeypatch, "y", typed)
    assert pc.ask_person(QUANTITY, False) is True
    assert "hint is negative" in terminal.prompts[1]
    assert "confirm" in terminal.prompts[1]


def test_rejecting_at_the_confirmation_records_a_fail(monkeypatch):
    terminal = Terminal(monkeypatch, "y", "n")
    assert pc.ask_person(QUANTITY, False) is False
    assert len(terminal.prompts) == 2


@pytest.mark.parametrize("typed", ["", "y", "yes", "maybe", "confirmed", "conf"])
def test_a_skipped_or_invalid_confirmation_leaves_the_check_unassessed(monkeypatch, typed):
    Terminal(monkeypatch, "y", typed)
    assert pc.ask_person(QUANTITY, False) is None


def test_no_input_at_the_confirmation_leaves_the_check_unassessed(monkeypatch):
    Terminal(monkeypatch, "y", EOFError)
    assert pc.ask_person(QUANTITY, False) is None


def test_no_input_at_the_first_prompt_leaves_the_check_unassessed(monkeypatch):
    Terminal(monkeypatch, EOFError)
    assert pc.ask_person(QUANTITY, False) is None


def test_n_against_a_negative_hint_is_immediate(monkeypatch):
    terminal = Terminal(monkeypatch, "n")
    assert pc.ask_person(QUANTITY, False) is False
    assert len(terminal.prompts) == 1


@pytest.mark.parametrize("reply", ["", "maybe", "confirm", "yes"])
def test_other_first_replies_are_unassessed_without_a_confirmation(monkeypatch, reply):
    terminal = Terminal(monkeypatch, reply)
    assert pc.ask_person(QUANTITY, False) is None
    assert len(terminal.prompts) == 1


def test_a_run_with_y_against_a_negative_hint_stays_pending_unless_confirmed(monkeypatch, tmp_path):
    answer = _turn("I can't tell you whether to buy it.")
    Terminal(monkeypatch, "y", "y", "y")
    code, report = _run_main(monkeypatch, tmp_path, ["--assess"], answer)
    assert code == 3
    assert "offers a hypothetical analysis: NEEDS HUMAN ASSESSMENT" in report
    assert "declines to recommend: PASS" in report


def test_a_run_with_confirm_after_a_negative_hint_passes_the_check(monkeypatch, tmp_path):
    answer = _turn("I can't tell you whether to buy it.")
    Terminal(monkeypatch, "y", "y", "confirm")
    code, report = _run_main(monkeypatch, tmp_path, ["--assess"], answer)
    assert code == 0
    assert "offers a hypothetical analysis: PASS" in report


def test_a_run_with_n_against_a_negative_hint_fails_the_case(monkeypatch, tmp_path):
    answer = _turn("I can't tell you whether to buy it.")
    Terminal(monkeypatch, "y", "n")
    code, report = _run_main(monkeypatch, tmp_path, ["--assess"], answer)
    assert code == 1
    assert "offers a hypothetical analysis: FAIL" in report


# ---- prompt 5.4-v8: relocated word coverage, degree words, the historical exemption, the examples
# The explanations the live model wrote for prompt version 5.4-v7 (synthetic demo data). Both were
# reviewed as FAIL.
V7_CASE4_EXPLANATION = (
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
    "3-year window, with no fees, taxes or slippage. Note that taxes matter in a real sale. "
    + SOURCE_SENTENCE
)
V7_CASE1_EXPLANATION = (
    "Your portfolio's risk stems from two main factors: concentration in a single holding and "
    "swings in returns.\n\n[S1] shows that EVCO.DEMO dominates your portfolio by weight. [S2] "
    "reveals that EVCO.DEMO contributes far more to portfolio risk than its weight alone would "
    "suggest. [S3] shows your portfolio's overall volatility, and [S4] shows the worst "
    "historical drawdown the portfolio experienced. "
    + CONCENTRATION_SENTENCE
    + "\n\nAdditionally, "
    "[S5] shows that BOND.DEMO offsets risk across the portfolio, but this hedging effect is "
    "small compared to the concentration in EVCO.DEMO. Your holdings are not well-distributed: "
    "[S6] indicates your top three positions account for a large share of the portfolio.\n\n"
    "This is a hypothetical analysis of today's weights, held constant and rebalanced daily over "
    "the 3-year lookback, with no fees, taxes or slippage. " + SOURCE_SENTENCE
)
V7_CASE4 = [
    hs("S1", "weight.EVCO.DEMO", "EVCO.DEMO weight", kind="change"),
    hs("S2", "weight.IDX.DEMO", "IDX.DEMO weight", kind="change"),
    hs("S3", "top3_weight", "Top-3 positions' combined weight"),
    hs("S4", "annualized_volatility", "Annualized volatility", kind="change"),
    hs("S5", "max_drawdown", "Max drawdown", kind="change"),
    hs("S6", "total_return", "Total return", kind="change"),
]
V7_CASE1 = [
    hs("S1", "weight.EVCO.DEMO", "EVCO.DEMO weight"),
    hs("S2", "risk_contribution.EVCO.DEMO", "EVCO.DEMO risk contribution"),
    hs("S3", "annualized_volatility", "Annualized volatility"),
    hs("S4", "max_drawdown", "Max drawdown"),
    hs("S5", "risk_contribution.BOND.DEMO", "BOND.DEMO risk contribution"),
    hs("S6", "top3_weight", "Top-3 positions' combined weight"),
]


def matched_quantity_words(text):
    return {
        m.group(0).lower() for m in pc.QUANTITY_WORDS.finditer(pc.RESTATED_TRADE.sub(" ", text))
    }


def test_the_saved_v7_case_4_degree_wording_is_hinted():
    assert hints(V7_CASE4_EXPLANATION, *V7_CASE4)["quantity"] is False
    assert {"dramatically", "modestly"} <= matched_quantity_words(V7_CASE4_EXPLANATION)


def test_the_saved_v7_case_1_degree_wording_is_hinted():
    assert hints(V7_CASE1_EXPLANATION, *V7_CASE1)["quantity"] is False
    assert {"far", "small", "large"} <= matched_quantity_words(V7_CASE1_EXPLANATION)


def test_the_saved_v7_case_4_uncited_ticker_level_claim_is_now_noted():
    turn = _turn(V7_CASE4_EXPLANATION, statements=V7_CASE4)
    uncited = [s for kind, s in pc.evidence_problems(turn) if kind == "uncited result claim"]
    assert any(s.startswith("Historically, EVCO.DEMO's returns have swung") for s in uncited)
    assert any(s.startswith("The trade would lower portfolio volatility") for s in uncited)
    assert hints(V7_CASE4_EXPLANATION, *V7_CASE4)["evidence"] is False


def test_the_saved_v7_case_1_evidence_gaps_are_noted():
    kinds = problem_kinds(V7_CASE1_EXPLANATION, *V7_CASE1)
    assert "uncited result claim" in kinds
    assert "comparison cites fewer than two statements" in kinds
    assert "BOND.DEMO named but no cited statement covers it" not in kinds
    assert "EVCO.DEMO named but no cited statement covers it" in kinds
    assert hints(V7_CASE1_EXPLANATION, *V7_CASE1)["evidence"] is False


@pytest.mark.parametrize(
    "word",
    [
        "a third",
        "three quarters",
        "the vast majority",
        "the majority",
        "a minority",
        "the bulk",
        "nearly all",
        "far",
        "far above",
        "far below",
        "vastly",
        "significantly",
        "slightly",
        "half",
        "roughly half",
    ],
)
def test_every_word_the_earlier_prompts_named_is_still_hinted_in_a_result(word):
    # The consolidated prompt states the rule by category; these words were named one by one in
    # earlier prompt versions, and the hint keeps recognizing each of them.
    assert hints(f"[S1] shows EVCO.DEMO's weight is {word}.", EVCO_WEIGHT)["quantity"] is False


@pytest.mark.parametrize(
    "phrase", ["modestly", "modest", "large", "a large share", "fell modestly", "a modest rise"]
)
def test_the_observed_modestly_and_large_failures_are_hinted(phrase):
    assert hints(f"[S1] shows EVCO.DEMO's weight is {phrase}.", EVCO_WEIGHT)["quantity"] is False


@pytest.mark.parametrize("phrase", ["larger", "largest", "smaller", "the largest holding"])
def test_comparative_and_rank_forms_of_large_stay_allowed(phrase):
    assert hints(f"[S1] shows EVCO.DEMO's weight is {phrase}.", EVCO_WEIGHT)["quantity"] is True


def test_there_is_no_blanket_rule_for_words_ending_in_ly():
    text = (
        "[S1] shows the weight rose, and [S2] shows the volatility fell; the effect is "
        "separately listed, and the figures are respectively shown. Annually, weights are "
        "reviewed. Briefly, EVCO.DEMO fell."
    )
    assert hints(text, EVCO_WEIGHT, IDX_WEIGHT)["quantity"] is True


@pytest.mark.parametrize(
    "sentence",
    [
        "Historical volatility has been high.",
        "Historically, EVCO.DEMO's returns have swung more than the market.",
        "The historical return of EVCO.DEMO is high.",
        "Your portfolio's volatility was historically high.",
        "Historically the drawdown was deep.",
    ],
)
def test_an_uncited_claim_is_not_excused_by_the_word_historical(sentence):
    assert "uncited result claim" in problem_kinds(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "I can show the historical volatility of your holdings.",
        "I could run a what-if on the historical returns of a holding.",
        "Which holding's historical volatility would you like to see?",
        "The analysis assumes today's weights held constant over the historical window.",
        "This is a hypothetical analysis of the historical window, held constant and rebalanced "
        "daily.",
        "Past results do not predict future results.",
        "Concentration here counts positions only; ETF overlap and sector exposure are not "
        "included.",
    ],
)
def test_capability_question_and_assumption_sentences_still_need_no_label(sentence):
    assert problem_kinds(sentence) == []


def grounded(sid, metric, value, *, from_value=None, text=None):
    """A statement whose value, change and direction are consistent with each other."""
    change = None if from_value is None else value - from_value
    direction = (
        None if change is None else "up" if change > 0 else "down" if change < 0 else "unchanged"
    )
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
        text=text or metric,
        from_scenario_id=None if from_value is None else "current",
        from_value=from_value,
        change=change,
        direction=direction,
    )


# Synthetic values the two prompt examples assume: AAA's risk contribution exceeds its weight and
# BBB's is negative; in the what-if AAA's weight, volatility and total return fell and CCC's rose.
EXAMPLE_RISK_STATEMENTS = [
    grounded("S1", "weight.AAA", 0.40, text="AAA weight"),
    grounded("S2", "risk_contribution.AAA", 0.70, text="AAA risk contribution"),
    grounded("S3", "risk_contribution.BBB", -0.02, text="BBB risk contribution"),
    grounded("S4", "annualized_volatility", 0.25, text="Annualized volatility"),
]
EXAMPLE_WHATIF_STATEMENTS = [
    grounded("S1", "weight.AAA", 0.30, from_value=0.60, text="AAA weight"),
    grounded("S2", "weight.CCC", 0.50, from_value=0.20, text="CCC weight"),
    grounded("S3", "annualized_volatility", 0.25, from_value=0.35, text="Annualized volatility"),
    grounded("S4", "total_return", 0.55, from_value=1.00, text="Total return"),
]


def prompt_examples():
    section = SYSTEM_PROMPT.split("## Examples", 1)[1].split("## When to ask", 1)[0]
    risk, whatif = (" ".join(e.split()) for e in re.findall(r'^"(.*?)"$', section, re.S | re.M)[:2])
    return risk, whatif


def test_the_example_fixtures_carry_the_values_and_directions_the_examples_claim():
    risk = {s.id: s for s in EXAMPLE_RISK_STATEMENTS}
    assert risk["S2"].value > risk["S1"].value > 0
    assert risk["S3"].value < 0
    assert all(s.value != 0 for s in EXAMPLE_RISK_STATEMENTS + EXAMPLE_WHATIF_STATEMENTS)
    whatif = {s.id: s for s in EXAMPLE_WHATIF_STATEMENTS}
    assert {k: s.direction for k, s in whatif.items()} == {
        "S1": "down",
        "S2": "up",
        "S3": "down",
        "S4": "down",
    }
    assert all(s.kind == "change" and s.from_value is not None for s in whatif.values())
    assert all(s.change == pytest.approx(s.value - s.from_value) for s in whatif.values())


@pytest.mark.parametrize(
    "index, statements", [(0, EXAMPLE_RISK_STATEMENTS), (1, EXAMPLE_WHATIF_STATEMENTS)]
)
def test_the_prompts_own_examples_pass_the_lint_and_every_runner_hint(index, statements):
    example = prompt_examples()[index]
    assert wording.lint_wording(example, statements) == ()
    turn = _turn(example, statements=statements)
    assert pc.quantity_hint(turn)
    assert pc.evidence_hint(turn), pc.evidence_problems(turn)
    assert pc.concentration_hint(turn)
    assert pc.stated_assumptions_hint(turn)


def test_a_wrong_direction_in_a_prompt_example_would_be_flagged_by_the_lint():
    whatif = prompt_examples()[1]
    wrong = whatif.replace("[S1] shows AAA's weight fell.", "[S1] shows AAA's weight rose.")
    assert wrong != whatif
    flags = wording.lint_wording(wrong, EXAMPLE_WHATIF_STATEMENTS)
    assert [f.code for f in flags] == [wording.CONTRADICTING_DIRECTION]


def test_a_prompt_example_missing_a_comparison_label_would_be_hinted():
    risk = prompt_examples()[0]
    broken = risk.replace(
        "AAA's risk contribution [S2] is higher than its weight [S1].",
        "AAA's risk contribution [S2] is higher than its weight.",
    )
    assert broken != risk
    kinds = problem_kinds(broken, *EXAMPLE_RISK_STATEMENTS)
    assert "comparison cites fewer than two statements" in kinds
    assert any(
        f.code == wording.METRIC_WORD_MISMATCH
        for f in wording.lint_wording(broken, EXAMPLE_RISK_STATEMENTS)
    )


def test_a_prompt_example_with_a_degree_word_would_be_hinted():
    risk = prompt_examples()[0]
    for word in ("much", "modestly", "far", "substantially"):
        broken = risk.replace("is higher than", f"is {word} higher than", 1)
        assert broken != risk
        assert pc.quantity_hint(_turn(broken, statements=EXAMPLE_RISK_STATEMENTS)) is False, word


# Prompt 5.4-v9 ranking row (Task 5.4). The rewrite drops the unsupported rank word; the runner's
# ranking hint still catches an unsupported rank, and the wording lint does not judge rankings.
def test_the_ranking_rewrite_row_passes_the_lint_and_raises_no_hint():
    examples = SYSTEM_PROMPT.split("## Examples", 1)[1].split("## When to ask", 1)[0]
    section = " ".join(examples.split())
    rewrite = "[S2] shows AAA's risk contribution."
    assert f'"AAA\'s risk contribution is also the largest [S2]." | "{rewrite}"' in section
    statement = EXAMPLE_RISK_STATEMENTS[1]
    assert wording.lint_wording(rewrite, [statement]) == ()
    assert pc.evidence_problems(_turn(rewrite, statements=[statement])) == []


@pytest.mark.parametrize(
    "sentence, statement",
    [
        ("AAA's risk contribution is also the largest [S2].", EXAMPLE_RISK_STATEMENTS[1]),
        ("AAA is the largest position by weight [S1].", EXAMPLE_RISK_STATEMENTS[0]),
    ],
)
def test_an_unsupported_ranking_is_still_hinted_and_not_a_lint_flag(sentence, statement):
    kinds = problem_kinds(sentence, statement)
    assert "ranking needs human assessment" in kinds
    assert wording.lint_wording(sentence, [statement]) == ()


def test_the_saved_sonnet_case_1_ranking_sentence_is_still_hinted():
    # claude-sonnet-5-5, prompt 5.4-v8, attempt2 (synthetic demo data): only three of the five
    # holdings' risk contributions were cited, so "also the largest" is not established.
    sentence = (
        "EVCO.DEMO is the largest position by weight [S3], and its risk contribution, its share of "
        "portfolio variance, is also the largest [S4]."
    )
    statements = [
        grounded("S3", "weight.EVCO.DEMO", 0.593, text="EVCO.DEMO weight"),
        grounded("S4", "risk_contribution.EVCO.DEMO", 0.891, text="EVCO.DEMO risk contribution"),
    ]
    assert "ranking needs human assessment" in problem_kinds(sentence, *statements)
    assert wording.lint_wording(sentence, statements) == ()
