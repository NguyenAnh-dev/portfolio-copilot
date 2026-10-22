"""The `compose_answer` schema: closed shapes, one field-reference shape with its own call id."""

import pytest
from agent_support import answer, value, vol_change
from pydantic import ValidationError

from copilot.agent.statements import ChangeStatement, ValueStatement, parse_answer


def test_value_and_change_statements_parse():
    parsed = parse_answer(
        answer(vol_change(), value("S2", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "x"))
    )
    first, second = parsed.statements
    assert isinstance(first, ChangeStatement) and isinstance(second, ValueStatement)
    assert first.from_.tool_call_id == "t1" and first.to.field == "after.annualized_volatility"
    assert second.source.scenario_id == "x"


def test_an_answer_may_have_no_statements():
    assert (
        parse_answer({"statements": [], "explanation": "Which holding do you mean?"}).statements
        == []
    )


def test_each_side_of_a_change_names_its_own_tool_call():
    statement = vol_change()
    statement["to"]["tool_call_id"] = "t2"
    parsed = parse_answer(answer(statement)).statements[0]
    assert (parsed.from_.tool_call_id, parsed.to.tool_call_id) == ("t1", "t2")


def _bad(raw):
    with pytest.raises(ValidationError):
        parse_answer(raw)


@pytest.mark.parametrize(
    "key, extra",
    [
        ("value", 0.248),
        ("text", "Volatility: 24.8%"),
        ("context_id", "a" * 64),
        ("tool_call_id", "t1"),  # the plan's statement-level id: each reference carries its own
    ],
)
def test_a_statement_cannot_carry_its_own_figure_text_or_context(key, extra):
    statement = vol_change()
    statement[key] = extra
    _bad(answer(statement))


@pytest.mark.parametrize("key", ["value", "context_id", "label", "unit"])
def test_a_field_reference_cannot_carry_extra_keys(key):
    statement = value("S1", "weight.EVCO.DEMO", "t1", "after.weight.EVCO.DEMO", "realloc:1")
    statement["source"][key] = "x"
    _bad(answer(statement))


@pytest.mark.parametrize("sid", ["S0", "s1", "S01", "S1a", "1", "", " S1"])
def test_statement_ids_are_S_and_a_positive_number(sid):
    _bad(answer(value(sid, "m", "t1", "f", "current"), explanation="x"))


@pytest.mark.parametrize(
    "raw",
    [
        {"statements": []},  # no explanation
        {"statements": [], "explanation": ""},
        {"explanation": "x"},  # no statements key
        {"statements": [], "explanation": "x", "extra": 1},
        {"statements": [{"id": "S1", "kind": "ratio", "metric": "m"}], "explanation": "x"},
        {"statements": [value("S1", 12, "t1", "f", "current")], "explanation": "[S1]"},
        {"statements": [value("S1", "m", "t1", 3, "current")], "explanation": "[S1]"},
        {"statements": [value("S1", "m", "t1", "", "current")], "explanation": "[S1]"},
        {"statements": "S1", "explanation": "x"},
        "not an object",
        None,
    ],
    ids=[
        "no-explanation",
        "empty-explanation",
        "no-statements",
        "extra-key",
        "unknown-kind",
        "numeric-metric",
        "numeric-field",
        "empty-field",
        "statements-string",
        "string",
        "none",
    ],
)
def test_malformed_answers_are_rejected(raw):
    _bad(raw)


def test_a_change_needs_both_sides():
    statement = vol_change()
    del statement["to"]
    _bad(answer(statement))
    statement = vol_change()
    statement["source"] = statement.pop("from")
    _bad(answer(statement))


def test_change_uses_the_from_key_on_the_wire():
    statement = vol_change()
    statement["from_"] = statement.pop("from")
    _bad(answer(statement))
