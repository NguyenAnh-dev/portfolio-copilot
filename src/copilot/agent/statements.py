"""The `compose_answer` schema (PLAN section 7, "Verified statements and explanations").

    {"statements": [
        {"id": "S1", "kind": "change", "metric": "annualized_volatility",
         "from": {"tool_call_id": "t1", "field": "before.annualized_volatility",
                  "scenario_id": "current"},
         "to":   {"tool_call_id": "t1", "field": "after.annualized_volatility",
                  "scenario_id": "realloc:1"}},
        {"id": "S2", "kind": "value", "metric": "weight.TSLA",
         "source": {"tool_call_id": "t1", "field": "after.weight.TSLA",
                    "scenario_id": "realloc:1"}}],
     "explanation": "... lowers volatility [S1] ... [S2] ..."}

A statement only points at tool fields; it never carries a figure, a text or a context of its own.
Every model forbids extra keys, so a `value`, `text` or `context_id` sent by the model is a schema
error: figures, labels, dates and contexts are read from the trusted tool results.

Field references. `source`, `from` and `to` share one shape, `FieldRef`, and each names its own
`tool_call_id`. This differs from the plan's illustrative JSON, where a change statement has a
single `tool_call_id`: with one id per reference, a change that pairs fields from two different
tool calls can be expressed, and the verifier rejects it explicitly (decided with the user during
Task 5.2).

A `value` statement cites one field; a `change` statement cites the same metric in two scenarios
of one tool call, and the renderer computes `to - from`. An answer may have no statements (a
clarifying question, an unsupported request, a tool error).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

STATEMENT_ID_PATTERN = r"^S[1-9][0-9]*$"

_Text = Annotated[str, Field(strict=True, min_length=1)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FieldRef(_Closed):
    tool_call_id: _Text
    field: _Text
    scenario_id: _Text


class ValueStatement(_Closed):
    id: Annotated[str, Field(strict=True, pattern=STATEMENT_ID_PATTERN)]
    kind: Literal["value"]
    metric: _Text
    source: FieldRef


class ChangeStatement(_Closed):
    id: Annotated[str, Field(strict=True, pattern=STATEMENT_ID_PATTERN)]
    kind: Literal["change"]
    metric: _Text
    from_: FieldRef = Field(alias="from")
    to: FieldRef

    def refs(self) -> tuple[FieldRef, FieldRef]:
        return (self.from_, self.to)


Statement = Annotated[ValueStatement | ChangeStatement, Field(discriminator="kind")]


class ComposeAnswer(_Closed):
    statements: list[Statement]
    explanation: _Text


def parse_answer(raw: object) -> ComposeAnswer:
    """The model's `compose_answer` input, parsed; raises `pydantic.ValidationError`."""
    return ComposeAnswer.model_validate(raw)
