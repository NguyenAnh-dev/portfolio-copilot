"""Hard verifier checks for a `compose_answer` (PLAN section 7, "Hard verifier checks").

`verify(answer, tool_results, current_base_portfolio_hash) -> VerificationReport` checks an answer
against this turn's tool results, keyed by tool call id. Every failure is reported with a stable
code and the statement id, so a retry message can name each problem; the answer is accepted only
when there are none.

Each reference (`source`, `from`, `to`) is resolved through the trusted results only:

1. the tool call exists in this turn and succeeded (`UNKNOWN_TOOL_CALL`, `FAILED_TOOL_CALL`);
2. the field has metadata (`UNKNOWN_FIELD`; a `null` value has none and is `NULL_FIELD`) and is a
   finite number (`NOT_A_FIGURE`);
3. the reference's `scenario_id` is the field's own (`SCENARIO_MISMATCH`), and the result
   describes that scenario (`UNKNOWN_SCENARIO`);
4. the window the field was computed over exists in the result's context (`MISSING_WINDOW`).

Then, per statement: the statement's `metric` is the field's metric (`METRIC_MISMATCH`) and has a
display name (`UNKNOWN_METRIC`); every referenced result has the current saved holdings'
`base_portfolio_hash` (`STALE_RESULT`; scenario hashes may differ from it by design). A change
statement must take both sides from the same tool call (`MIXED_TOOL_CALLS`, whatever the two
contexts are), with the same unit and window kind (`UNIT_MISMATCH`, `WINDOW_KIND_MISMATCH`) and two
different scenarios (`SAME_SCENARIO`). Contexts are read from the results, never from the model;
since one result has one context, two references to one call always share it, so
`CONTEXT_MISMATCH` is a defensive check that fires only alongside `MIXED_TOOL_CALLS`.

Answer level: statement ids are unique (`DUPLICATE_STATEMENT_ID`); every [S#] label in the
explanation names a statement (`UNKNOWN_LABEL`) and every statement is referenced
(`UNREFERENCED_STATEMENT`); the explanation contains no percent or currency figure
(`FIGURE_IN_PROSE`). A malformed answer is `INVALID_SCHEMA` and nothing else is checked.

Figures in prose. `figures_in_prose` is a bounded syntax check, not a grounding check. It finds,
case-insensitively and allowing spaces, hyphens and a sign:

* a numeral followed by %, percent, per cent, pct, percentage points, pp, points, pts, basis
  points, bps or bp ("12%", "6 percentage points", "20bps", "-6.4 points");
* a currency sign or code before a numeral ("$2,500", "-$300", "USD 300", "€100"), or a currency
  word, code or sign after one, optionally with a scale word in between ("2,500 dollars",
  "100€", "2,500$", "300 EUR", "300 pounds", "3 million dollars", "3k dollars", "3m USD");
* any decimal numeral, including a leading-dot one ("0.25 vol", "beta of 1.12", ".25").

Whole numerals with none of these are ordinary text and pass ("S&P 500", "2020", "the 3-year
window", "top-3", "[S1]").

The check is deliberately bounded, not a financial-claim detector, and its known limits are pinned
by tests. Known misses: "beta is 2", "ten percent" and "twenty basis points" pass, so passing does
not mean the prose is grounded; the model's instructions must forbid analytical figures more
broadly than this check enforces, and wording is judged by the eval-only `lint_wording`. Known
false positives: "the 2010 euro crisis" (a year before a currency word) and "3 points to
consider" are blocked; the retry can rephrase them ("the euro crisis of 2010"). Year-shaped
numbers are not exempted, because that would also let genuine amounts through.
"""

import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from copilot.agent.metrics import UnknownMetric, metric_label
from copilot.agent.statements import (
    ChangeStatement,
    ComposeAnswer,
    FieldRef,
    Statement,
    parse_answer,
)
from copilot.tools.envelope import ToolResult
from copilot.tools.field_metadata import FieldMeta, iter_null_paths, path_text

INVALID_SCHEMA = "INVALID_SCHEMA"
DUPLICATE_STATEMENT_ID = "DUPLICATE_STATEMENT_ID"
UNKNOWN_TOOL_CALL = "UNKNOWN_TOOL_CALL"
FAILED_TOOL_CALL = "FAILED_TOOL_CALL"
UNKNOWN_FIELD = "UNKNOWN_FIELD"
NULL_FIELD = "NULL_FIELD"
NOT_A_FIGURE = "NOT_A_FIGURE"
SCENARIO_MISMATCH = "SCENARIO_MISMATCH"
UNKNOWN_SCENARIO = "UNKNOWN_SCENARIO"
MISSING_WINDOW = "MISSING_WINDOW"
METRIC_MISMATCH = "METRIC_MISMATCH"
UNKNOWN_METRIC = "UNKNOWN_METRIC"
STALE_RESULT = "STALE_RESULT"
MIXED_TOOL_CALLS = "MIXED_TOOL_CALLS"
CONTEXT_MISMATCH = "CONTEXT_MISMATCH"
UNIT_MISMATCH = "UNIT_MISMATCH"
WINDOW_KIND_MISMATCH = "WINDOW_KIND_MISMATCH"
SAME_SCENARIO = "SAME_SCENARIO"
UNKNOWN_LABEL = "UNKNOWN_LABEL"
UNREFERENCED_STATEMENT = "UNREFERENCED_STATEMENT"
FIGURE_IN_PROSE = "FIGURE_IN_PROSE"

LABEL = re.compile(r"\[(S\d+)\]")

_SIGN = r"[+\-−]?"
_NUMERAL = r"(?:\d[\d,]*(?:\.\d+)?|\.\d+)"
_GAP = r"[\s\-]*"
_PERCENT_UNIT = (
    r"(?:%|percent(?:age)?\s*points?\b|per\s*cent\b|percent\b|pct\b|pp\b|p\.\s*p\.|"
    r"basis\s*points?\b|bps\b|bp\b|points?\b|pts?\b)"
)
_SCALE = r"(?:\s*(?:k|m|mm|bn|b|thousand|million|billion|trillion)\b)?"
_CURRENCY_AFTER = r"(?:(?:(?:us\s*)?dollars?|usd|eur|euros?|gbp|pounds?|cents?|bucks)\b|\$|€|£)"
_FIGURE = re.compile(
    "|".join(
        (
            rf"{_SIGN}{_NUMERAL}{_GAP}{_PERCENT_UNIT}",
            rf"{_SIGN}\s*(?:\$|€|£)\s*{_SIGN}\s*{_NUMERAL}",
            rf"\b(?:USD|EUR|GBP)\s*{_SIGN}\s*{_NUMERAL}",
            rf"{_SIGN}{_NUMERAL}{_SCALE}{_GAP}{_CURRENCY_AFTER}",
            rf"(?<![\d.]){_SIGN}\d+\.\d+",
            rf"(?<![\w.]){_SIGN}\.\d+",
        )
    ),
    re.IGNORECASE,
)


def figures_in_prose(text: str) -> list[str]:
    """Percent, currency and decimal figures in `text`, in order (see the module docstring)."""
    return [m.group(0).strip() for m in _FIGURE.finditer(text)]


@dataclass(frozen=True)
class VerificationError:
    code: str
    message: str
    statement_id: str | None = None


@dataclass(frozen=True)
class VerificationReport:
    errors: tuple[VerificationError, ...]
    answer: ComposeAnswer | None  # None when the answer did not match the schema

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def codes(self) -> list[str]:
        return [e.code for e in self.errors]


@dataclass(frozen=True)
class ResolvedField:
    """A reference resolved through a trusted tool result."""

    tool_call_id: str
    field: str
    result: ToolResult
    meta: FieldMeta
    value: int | float


class _Unresolved(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _echo(text: str, limit: int = 60) -> str:
    text = " ".join(text.split())
    return repr(text if len(text) <= limit else text[: limit - 1] + "…")


def _leaf_values(results: object, prefix: tuple = ()) -> Iterator[tuple[str, object]]:
    if isinstance(results, dict):
        for key, child in results.items():
            yield from _leaf_values(child, (*prefix, key))
    elif isinstance(results, list):
        for index, child in enumerate(results):
            yield from _leaf_values(child, (*prefix, index))
    else:
        yield path_text(prefix), results


def _is_figure(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _resolve(ref: FieldRef, tool_results: Mapping[str, ToolResult]) -> ResolvedField:
    call = _echo(ref.tool_call_id)
    result = tool_results.get(ref.tool_call_id)
    if result is None:
        raise _Unresolved(UNKNOWN_TOOL_CALL, f"tool call {call} is not in this turn's results")
    if not result.ok or result.context is None:
        raise _Unresolved(FAILED_TOOL_CALL, f"tool call {call} failed and has no results to cite")
    field = _echo(ref.field)
    meta = result.fields.get(ref.field)
    if meta is None:
        if ref.field in set(iter_null_paths(result.results)):
            raise _Unresolved(
                NULL_FIELD, f"field {field} of {call} is unavailable (null) and cannot be cited"
            )
        raise _Unresolved(UNKNOWN_FIELD, f"tool call {call} has no field {field}")
    value = dict(_leaf_values(result.results)).get(ref.field)
    if not _is_figure(value):
        raise _Unresolved(NOT_A_FIGURE, f"field {field} of {call} is not a finite number")
    if ref.scenario_id != meta.scenario_id:
        raise _Unresolved(
            SCENARIO_MISMATCH,
            f"field {field} belongs to scenario {meta.scenario_id!r}, not {_echo(ref.scenario_id)}",
        )
    if meta.scenario_id not in result.scenarios:
        raise _Unresolved(
            UNKNOWN_SCENARIO, f"tool call {call} does not describe scenario {meta.scenario_id!r}"
        )
    window = {
        "risk": result.context.risk_window,
        "performance": result.context.performance_window,
    }
    if meta.window_kind in window and window[meta.window_kind] is None:
        raise _Unresolved(
            MISSING_WINDOW, f"tool call {call} has no {meta.window_kind} window for {field}"
        )
    return ResolvedField(ref.tool_call_id, ref.field, result, meta, value)


def _refs(statement: Statement) -> tuple[FieldRef, ...]:
    if isinstance(statement, ChangeStatement):
        return statement.refs()
    return (statement.source,)


def check_statement(
    statement: Statement, tool_results: Mapping[str, ToolResult]
) -> tuple[list[VerificationError], list[ResolvedField]]:
    """Every structural check on one statement except freshness, and the references it resolved.
    The renderer uses this too, so it can never render a statement that fails these checks."""
    sid = statement.id
    errors: list[VerificationError] = []
    resolved: list[ResolvedField] = []

    def fail(code: str, message: str) -> None:
        errors.append(VerificationError(code, f"{sid}: {message}", sid))

    if isinstance(statement, ChangeStatement):
        a, b = statement.from_, statement.to
        if a.tool_call_id != b.tool_call_id:
            fail(
                MIXED_TOOL_CALLS,
                "both sides of a change must come from the same tool call, not "
                f"{_echo(a.tool_call_id)} and {_echo(b.tool_call_id)}",
            )
    for ref in _refs(statement):
        try:
            resolved.append(_resolve(ref, tool_results))
        except _Unresolved as exc:
            fail(exc.code, str(exc))
    for r in resolved:
        if statement.metric != r.meta.metric:
            fail(
                METRIC_MISMATCH,
                f"field {_echo(r.field)} is metric {r.meta.metric!r}, "
                f"not {_echo(statement.metric)}",
            )
    if resolved and all(statement.metric == r.meta.metric for r in resolved):
        try:
            metric_label(
                statement.metric,
                benchmark=resolved[0].result.context.benchmark,
                results=resolved[0].result.results,
            )
        except UnknownMetric:
            fail(UNKNOWN_METRIC, f"metric {_echo(statement.metric)} has no display name")
    if isinstance(statement, ChangeStatement) and len(resolved) == 2:
        before, after = resolved
        if before.result.context.context_id != after.result.context.context_id:
            fail(
                CONTEXT_MISMATCH,
                "the two sides have different analysis contexts (dates, data version, "
                "benchmark or assumptions)",
            )
        if before.meta.unit != after.meta.unit:
            fail(UNIT_MISMATCH, f"units differ: {before.meta.unit!r} and {after.meta.unit!r}")
        if before.meta.window_kind != after.meta.window_kind:
            fail(
                WINDOW_KIND_MISMATCH,
                f"window kinds differ: {before.meta.window_kind!r} and {after.meta.window_kind!r}",
            )
        if before.meta.scenario_id == after.meta.scenario_id:
            fail(
                SAME_SCENARIO,
                f"a change compares two scenarios; both sides are {before.meta.scenario_id!r}",
            )
    return errors, resolved


def _schema_message(exc: ValidationError) -> str:
    parts = [f"{'.'.join(str(p) for p in e['loc']) or 'answer'}: {e['msg']}" for e in exc.errors()]
    shown = "; ".join(parts[:5])
    more = f" (and {len(parts) - 5} more)" if len(parts) > 5 else ""
    return f"compose_answer does not match the schema: {shown}{more}"


def verify(
    answer: object,
    tool_results: Mapping[str, ToolResult],
    current_base_portfolio_hash: str,
) -> VerificationReport:
    """Run every hard check. `answer` is the model's raw `compose_answer` input (or a parsed
    `ComposeAnswer`); `tool_results` maps this turn's tool call ids to their results."""
    if isinstance(answer, ComposeAnswer):
        parsed = answer
    else:
        try:
            parsed = parse_answer(answer)
        except ValidationError as exc:
            return VerificationReport(
                (VerificationError(INVALID_SCHEMA, _schema_message(exc)),), None
            )

    errors: list[VerificationError] = []
    ids = [s.id for s in parsed.statements]
    for duplicate in dict.fromkeys(i for i in ids if ids.count(i) > 1):
        errors.append(
            VerificationError(
                DUPLICATE_STATEMENT_ID, f"{duplicate}: statement id used more than once", duplicate
            )
        )

    for statement in parsed.statements:
        statement_errors, _ = check_statement(statement, tool_results)
        errors.extend(statement_errors)
        for call_id in dict.fromkeys(ref.tool_call_id for ref in _refs(statement)):
            result = tool_results.get(call_id)
            if result is None or not result.ok:
                continue  # already reported
            if result.base_portfolio_hash != current_base_portfolio_hash:
                errors.append(
                    VerificationError(
                        STALE_RESULT,
                        f"{statement.id}: tool call {_echo(call_id)} was computed for holdings "
                        "that have since changed; run the tools again",
                        statement.id,
                    )
                )

    labels = list(dict.fromkeys(LABEL.findall(parsed.explanation)))
    known = set(ids)
    for label in labels:
        if label not in known:
            errors.append(
                VerificationError(
                    UNKNOWN_LABEL, f"[{label}] in the explanation names no statement", label
                )
            )
    for sid in dict.fromkeys(ids):
        if sid not in labels:
            errors.append(
                VerificationError(
                    UNREFERENCED_STATEMENT,
                    f"{sid}: the explanation never references [{sid}]",
                    sid,
                )
            )

    figures = figures_in_prose(parsed.explanation)
    if figures:
        shown = ", ".join(_echo(f, 30) for f in figures[:5])
        errors.append(
            VerificationError(
                FIGURE_IN_PROSE,
                f"the explanation contains figures ({shown}); percent, currency and decimal "
                "figures must be statements",
            )
        )
    return VerificationReport(tuple(errors), parsed)
