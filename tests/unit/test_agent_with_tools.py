"""The verifier and renderer on real tool envelopes (synthetic prices, no network, no LLM)."""

import pytest
from tools_support import IDENTITY, make_registry

from copilot.agent.render import render_statements
from copilot.agent.verifier import MIXED_TOOL_CALLS, STALE_RESULT, verify
from copilot.domain import Holding
from copilot.engine.context import base_portfolio_hash
from copilot.market_data.synthetic_provider import SYNTHETIC_SOURCE

CALLS = {
    "t1": ("get_portfolio_summary", {}),
    "t2": ("analyze_portfolio_risk", {"lookback": "1y"}),
    "t3": ("compare_with_benchmark", {"lookback": "1y"}),
    "t4": (
        "simulate_reallocation",
        {
            "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}],
            "lookback": "1y",
        },
    ),
}


@pytest.fixture
def tool_results(concentrated_holdings, synthetic_service):
    registry = make_registry(concentrated_holdings, synthetic_service)
    results = {call_id: registry.dispatch(name, args) for call_id, (name, args) in CALLS.items()}
    assert all(r.ok for r in results.values())
    return results


def _answer(statements):
    labels = " ".join(f"[{s['id']}]" for s in statements)
    return {"statements": statements, "explanation": f"The figures are in {labels}."}


def _ref(call_id, path, meta):
    return {"tool_call_id": call_id, "field": path, "scenario_id": meta.scenario_id}


def test_every_field_of_every_tool_verifies_and_renders(tool_results, concentrated_holdings):
    statements = []
    for call_id, result in tool_results.items():
        for path, meta in result.fields.items():
            statements.append(
                {
                    "id": f"S{len(statements) + 1}",
                    "kind": "value",
                    "metric": meta.metric,
                    "source": _ref(call_id, path, meta),
                }
            )
    raw = _answer(statements)
    report = verify(raw, tool_results, base_portfolio_hash(concentrated_holdings))
    assert report.ok, report.errors[:3]
    rendered = render_statements(report.answer, tool_results)
    assert len(rendered) == len(statements) > 100
    for s in rendered:
        assert f"· Data: {SYNTHETIC_SOURCE}." in s.text
        assert "Valuation session " in s.text


def test_every_before_after_pair_verifies_and_renders_as_a_change(
    tool_results, concentrated_holdings
):
    result = tool_results["t4"]
    pairs = [
        (path, "after." + path.removeprefix("before."))
        for path in result.fields
        if path.startswith("before.") and "after." + path.removeprefix("before.") in result.fields
    ]
    assert len(pairs) > 10
    statements = []
    for before, after in pairs:
        meta_b, meta_a = result.fields[before], result.fields[after]
        forward = (_ref("t4", before, meta_b), _ref("t4", after, meta_a))
        for sides in (forward, forward[::-1]):
            statements.append(
                {
                    "id": f"S{len(statements) + 1}",
                    "kind": "change",
                    "metric": meta_b.metric,
                    "from": sides[0],
                    "to": sides[1],
                }
            )
    report = verify(_answer(statements), tool_results, base_portfolio_hash(concentrated_holdings))
    assert report.ok, report.errors[:3]
    rendered = render_statements(report.answer, tool_results)
    for forward, backward in zip(rendered[::2], rendered[1::2], strict=True):
        assert forward.change == pytest.approx(forward.value - forward.from_value, **IDENTITY)
        assert backward.change == pytest.approx(-forward.change, **IDENTITY)
        assert forward.scenario_id == backward.from_scenario_id == "realloc:1"
        assert forward.context_id == backward.context_id == result.context.context_id


def test_editing_saved_holdings_makes_every_result_stale(tool_results, concentrated_holdings):
    edited = [
        Holding(ticker=h.ticker, shares="201" if h.ticker == "EVCO.DEMO" else h.shares)
        for h in concentrated_holdings
    ]
    meta = tool_results["t4"].fields["after.annualized_volatility"]
    statement = {
        "id": "S1",
        "kind": "value",
        "metric": meta.metric,
        "source": _ref("t4", "after.annualized_volatility", meta),
    }
    assert verify(_answer([statement]), tool_results, base_portfolio_hash(concentrated_holdings)).ok
    report = verify(_answer([statement]), tool_results, base_portfolio_hash(edited))
    assert report.codes == [STALE_RESULT]


def test_a_change_across_the_risk_tool_and_the_simulation_is_rejected(
    tool_results, concentrated_holdings
):
    statement = {
        "id": "S1",
        "kind": "change",
        "metric": "annualized_volatility",
        "from": {"tool_call_id": "t2", "field": "annualized_volatility", "scenario_id": "current"},
        "to": {
            "tool_call_id": "t4",
            "field": "after.annualized_volatility",
            "scenario_id": "realloc:1",
        },
    }
    report = verify(_answer([statement]), tool_results, base_portfolio_hash(concentrated_holdings))
    assert MIXED_TOOL_CALLS in report.codes
