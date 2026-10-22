"""Hand-built tool results for the verifier, renderer and wording tests: synthetic, no LLM."""

from datetime import UTC, date, datetime

from copilot.engine.alignment import PerformanceWindow, RiskWindow
from copilot.engine.analysis import CURRENT
from copilot.engine.context import DataVersion, build_context
from copilot.market_data.synthetic_provider import SYNTHETIC_SOURCE
from copilot.tools.envelope import ScenarioInfo, ToolResult
from copilot.tools.field_metadata import FieldCollector
from copilot.tools.handlers import CURRENT_LABEL, REALLOCATION_LABEL

BASE = "b" * 64
OTHER_BASE = "e" * 64
SCENARIO_HASH = "c" * 64
SESSION = date(2026, 10, 20)
RISK = RiskWindow(date(2023, 10, 2), date(2026, 10, 20), 750)
PERFORMANCE = PerformanceWindow(date(2023, 9, 29), date(2026, 10, 20), 751)
SOURCE = SYNTHETIC_SOURCE
TAIL_RISK = (
    "Hypothetical, risk window 2023-10-02 – 2026-10-20 (750 daily returns). "
    f"Valuation session 2026-10-20 · Data: {SOURCE}."
)
TAIL_PERFORMANCE = (
    "Hypothetical, performance window 2023-09-29 – 2026-10-20 (751 sessions). "
    f"Valuation session 2026-10-20 · Data: {SOURCE}."
)
TAIL_VALUATION = f"At the valuation session close. Valuation session 2026-10-20 · Data: {SOURCE}."
TAIL_HYPOTHETICAL_VALUATION = (
    f"Hypothetical, at the valuation session close. Valuation session 2026-10-20 · Data: {SOURCE}."
)
REALLOC_1 = f"{REALLOCATION_LABEL} (realloc:1)"


def make_context(*, fetch_id="f1", risk=RISK, performance=PERFORMANCE, benchmark="IDX.DEMO"):
    fetched = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)
    return build_context(
        [
            DataVersion("EVCO.DEMO", fetch_id, SOURCE, fetched),
            DataVersion("IDX.DEMO", fetch_id, SOURCE, fetched),
        ],
        SESSION,
        performance,
        risk,
        benchmark,
        ("No fees, taxes or slippage.",),
    )


def make_result(rows, *, scenarios=None, base=BASE, context=None, nulls=()):
    """rows: (path, value, metric, unit, scenario_id, window_kind)."""
    collector = FieldCollector()
    for path, value, metric, unit, sid, kind in rows:
        collector.add(path, value, metric=metric, unit=unit, scenario_id=sid, window_kind=kind)
    for path in nulls:
        collector.add_null(path)
    if scenarios is None:
        scenarios = {CURRENT: ScenarioInfo(base, CURRENT_LABEL)}
    return ToolResult(
        ok=True,
        base_portfolio_hash=base,
        context=context or make_context(),
        scenarios=scenarios,
        results=collector.results,
        fields=collector.fields,
    )


def reallocation_result(*, number=1, base=BASE, context=None, before_vol=0.312, after_vol=0.248):
    """A `simulate_reallocation`-shaped result: before is "current", after is realloc:<n>."""
    sid = f"realloc:{number}"
    rows = []
    for side, s, vol, weight, dd, rc, eff in (
        ("before", CURRENT, before_vol, 0.4, -0.25, 0.7, 1.47),
        ("after", sid, after_vol, 0.2, -0.2, 0.45, 2.777),
    ):
        rows += [
            ((side, "annualized_volatility"), vol, "annualized_volatility", "pct", s, "risk"),
            ((side, "max_drawdown"), dd, "max_drawdown", "pct", s, "performance"),
            ((side, "total_value"), 6250.0, "total_value", "usd", s, "valuation"),
            (
                (side, "effective_positions"),
                eff,
                "effective_positions",
                "positions",
                s,
                "valuation",
            ),
            ((side, "weight", "EVCO.DEMO"), weight, "weight.EVCO.DEMO", "pct", s, "valuation"),
            (
                (side, "risk_contribution", "EVCO.DEMO"),
                rc,
                "risk_contribution.EVCO.DEMO",
                "pct",
                s,
                "risk",
            ),
        ]
    return make_result(
        rows,
        scenarios={
            CURRENT: ScenarioInfo(base, CURRENT_LABEL),
            sid: ScenarioInfo(SCENARIO_HASH, REALLOCATION_LABEL),
        },
        base=base,
        context=context,
        nulls=[("before", "total_return"), ("after", "total_return")],
    )


def analysis_result(*, base=BASE, context=None):
    """An `analyze_portfolio_risk`-shaped result for the current holdings."""
    return make_result(
        [
            (("annualized_volatility",), 0.312, "annualized_volatility", "pct", CURRENT, "risk"),
            (("weight", "EVCO.DEMO"), 0.4, "weight.EVCO.DEMO", "pct", CURRENT, "valuation"),
            (("max_drawdown",), -0.25, "max_drawdown", "pct", CURRENT, "performance"),
        ],
        base=base,
        context=context,
    )


def ref(call, field, scenario):
    return {"tool_call_id": call, "field": field, "scenario_id": scenario}


def value(sid, metric, call, field, scenario):
    return {"id": sid, "kind": "value", "metric": metric, "source": ref(call, field, scenario)}


def change(sid, metric, from_ref, to_ref):
    return {"id": sid, "kind": "change", "metric": metric, "from": from_ref, "to": to_ref}


def vol_change(sid="S1", call="t1", number=1):
    return change(
        sid,
        "annualized_volatility",
        ref(call, "before.annualized_volatility", CURRENT),
        ref(call, "after.annualized_volatility", f"realloc:{number}"),
    )


def answer(*statements, explanation=None):
    if explanation is None:
        explanation = "See " + " ".join(f"[{s['id']}]" for s in statements) + "."
    return {"statements": list(statements), "explanation": explanation}
