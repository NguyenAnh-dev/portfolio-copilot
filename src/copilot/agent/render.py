"""The statement renderer (PLAN section 7, "Verified statements and explanations").

`render_statements(answer, tool_results)` writes the full text of each statement from the trusted
tool results: metric name, scenario, value, the window the value was computed over, the valuation
session and the data source. Nothing in the text comes from the model except which fields to show.
Render only an answer `verify` accepted; this module re-runs the structural checks (not freshness,
which needs the current holdings) and raises `ValueError` rather than render a statement that fails
them. Freshness is enforced at the integration boundary: the caller verifies against the current
holdings hash immediately before rendering and renders `report.answer` only when `report.ok`.

    Annualized volatility, Hypothetical reallocation (saved holdings unchanged) (realloc:1): 24.8%
    (Current saved holdings: 31.2%; change: −6.4 percentage points). Hypothetical, risk window
    2023-10-02 – 2026-10-20 (750 daily returns). Valuation session 2026-10-20 · Data: Synthetic
    demo data (not real market prices).

Scenario names are the result's own labels, with the scenario id appended for a hypothetical
scenario so two simulations in one answer stay distinguishable. A change statement names both of
its scenarios, `to` first, and its change is `to - from`, so a statement written the other way
round shows the same two values with the labels swapped and the sign reversed.

Rounding happens here only, for display (PLAN section 5): percentages to one decimal place,
dollars to cents, ratios (beta, correlation, HHI) and effective positions to two decimals, shares
to at most six decimals, counts as integers. Each float is converted to `Decimal` exactly and
rounded half-to-even once, so the shown digits are those of the stored value (multiplying by 100
in float64 first could move a value across a rounding boundary). Every step runs in a private
context or is exact, so the caller's decimal context never changes the text. A change is
computed exactly from the two unrounded values and then rounded; it is not the difference of the
two shown values, and a change that rounds to zero is shown without a sign. `direction` is the
sign of the exact change.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal

from copilot.agent.metrics import metric_label
from copilot.agent.statements import ChangeStatement, ComposeAnswer, Statement
from copilot.agent.verifier import ResolvedField, check_statement
from copilot.engine.analysis import CURRENT
from copilot.engine.context import AnalysisContext
from copilot.tools.envelope import ToolResult

MINUS = "−"
# Enough digits for the exact difference of any two finite float64 values.
_EXACT = Context(prec=2000, rounding=ROUND_HALF_EVEN)
_DECIMALS = {"pct": 1, "usd": 2, "shares": 6, "ratio": 2, "positions": 2, "count": 0}

UP, DOWN, UNCHANGED = "up", "down", "unchanged"


@dataclass(frozen=True)
class RenderedStatement:
    id: str
    kind: str  # "value" or "change"
    metric: str
    unit: str
    window_kind: str
    tool_call_id: str
    context_id: str
    scenario_id: str  # the cited scenario; for a change, the `to` side
    value: int | float  # the unrounded value; for a change, the `to` side
    text: str
    from_scenario_id: str | None = None
    from_value: int | float | None = None
    change: float | None = None  # to - from, unrounded
    direction: str | None = None  # "up", "down" or "unchanged": the sign of the exact change


def _rounded(exact: Decimal, unit: str) -> Decimal:
    shown = exact.scaleb(2, _EXACT) if unit == "pct" else exact
    return shown.quantize(Decimal(1).scaleb(-_DECIMALS[unit]), context=_EXACT)


def _digits(rounded: Decimal, unit: str) -> str:
    # copy_abs, not abs(): abs() rounds to the calling thread's decimal context (28 digits by
    # default), which would drop digits and decimals from a large value
    text = format(rounded.copy_abs(), ",f")
    if unit == "shares" and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _with_unit(sign: str, digits: str, unit: str, change: bool) -> str:
    if unit == "pct":
        return f"{sign}{digits} percentage points" if change else f"{sign}{digits}%"
    if unit == "usd":
        return f"{sign}${digits}"
    return f"{sign}{digits}"


def format_value(value: int | float, unit: str) -> str:
    """A value as shown in a statement ("24.8%", "−$1,234.50", "1.12")."""
    rounded = _rounded(Decimal(value), unit)
    return _with_unit(MINUS if rounded < 0 else "", _digits(rounded, unit), unit, change=False)


def format_change(exact: Decimal, unit: str) -> str:
    """A change as shown in a statement ("−6.4 percentage points", "+$12.00", "0.00")."""
    rounded = _rounded(exact, unit)
    sign = "" if rounded == 0 else ("+" if rounded > 0 else MINUS)
    return _with_unit(sign, _digits(rounded, unit), unit, change=True)


def _scenario_name(result: ToolResult, scenario_id: str) -> str:
    label = result.scenarios[scenario_id].label
    return label if scenario_id == CURRENT else f"{label} ({scenario_id})"


def _basis(context: AnalysisContext, window_kind: str, hypothetical: bool) -> str:
    if window_kind == "risk":
        w = context.risk_window
        return f"Hypothetical, risk window {w.start} – {w.end} ({w.observations:,} daily returns)."
    if window_kind == "performance":
        w = context.performance_window
        return f"Hypothetical, performance window {w.start} – {w.end} ({w.sessions:,} sessions)."
    return (
        "Hypothetical, at the valuation session close."
        if hypothetical
        else "At the valuation session close."
    )


def _provenance(context: AnalysisContext) -> str:
    sources = "; ".join(sorted({d.source for d in context.data_version}))
    return f"Valuation session {context.valuation_session} · Data: {sources}."


def _render_one(statement: Statement, resolved: list[ResolvedField]) -> RenderedStatement:
    last = resolved[-1]
    result, meta, context = last.result, last.meta, last.result.context
    label = metric_label(statement.metric, benchmark=context.benchmark, results=result.results)
    scenario_ids = [r.meta.scenario_id for r in resolved]
    tail = (
        f"{_basis(context, meta.window_kind, any(s != CURRENT for s in scenario_ids))} "
        f"{_provenance(context)}"
    )
    common = dict(
        id=statement.id,
        kind=statement.kind,
        metric=statement.metric,
        unit=meta.unit,
        window_kind=meta.window_kind,
        tool_call_id=last.tool_call_id,
        context_id=context.context_id,
        scenario_id=meta.scenario_id,
        value=last.value,
    )
    shown = format_value(last.value, meta.unit)
    if not isinstance(statement, ChangeStatement):
        text = f"{label}, {_scenario_name(result, meta.scenario_id)}: {shown}. {tail}"
        return RenderedStatement(**common, text=text)

    before = resolved[0]
    exact = _EXACT.subtract(Decimal(last.value), Decimal(before.value))
    direction = UP if exact > 0 else DOWN if exact < 0 else UNCHANGED
    text = (
        f"{label}, {_scenario_name(result, meta.scenario_id)}: {shown} "
        f"({_scenario_name(before.result, before.meta.scenario_id)}: "
        f"{format_value(before.value, before.meta.unit)}; "
        f"change: {format_change(exact, meta.unit)}). {tail}"
    )
    return RenderedStatement(
        **common,
        text=text,
        from_scenario_id=before.meta.scenario_id,
        from_value=before.value,
        change=float(exact),
        direction=direction,
    )


def render_statements(
    answer: ComposeAnswer, tool_results: Mapping[str, ToolResult]
) -> tuple[RenderedStatement, ...]:
    """The full text of every statement, in answer order. Raises `ValueError` for a statement that
    fails the structural checks."""
    rendered = []
    for statement in answer.statements:
        errors, resolved = check_statement(statement, tool_results)
        if errors:
            raise ValueError(f"cannot render {statement.id}: {errors[0].message}")
        rendered.append(_render_one(statement, resolved))
    return tuple(rendered)
