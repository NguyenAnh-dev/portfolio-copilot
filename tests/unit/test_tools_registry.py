"""`dispatch`: structured errors, tool allow-list, scenario counter, isolation, no mutation."""

import json
from decimal import Decimal

import pandas as pd
import pytest
from tools_support import make_registry, make_service

from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.market_data.calendar import consecutive_sessions
from copilot.market_data.provider import (
    PriceSeries,
    ProviderUnavailable,
    RateLimited,
    UnknownTicker,
)
from copilot.market_data.synthetic_provider import SyntheticProvider
from copilot.tools import TOOL_NAMES, ToolRegistry
from copilot.tools.envelope import ERROR_CODES, MAX_MESSAGE_LENGTH
from copilot.tools.schemas import TradeArgs

HALF_EVCO = {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}]}
QUARTER_EVCO = {
    "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.25, "buy_ticker": "IDX.DEMO"}]
}
ALL_FOUR = [
    ("get_portfolio_summary", {}),
    ("analyze_portfolio_risk", {"lookback": "1y"}),
    ("compare_with_benchmark", {"lookback": "1y"}),
    ("simulate_reallocation", HALF_EVCO),
]


def _exploding_getter():
    raise AssertionError("holdings must not be read for this call")


def _assert_structured_error(result, code):
    assert result.ok is False
    assert result.error is not None and result.error.code == code
    assert result.error.code in ERROR_CODES
    assert 0 < len(result.error.message) <= MAX_MESSAGE_LENGTH
    assert result.results == {} and result.fields == {} and result.scenarios == {}
    assert result.context is None and result.base_portfolio_hash is None
    as_dict = result.to_dict()
    assert as_dict["ok"] is False and as_dict["error"]["code"] == code
    json.dumps(as_dict)


# --- unknown tool ---------------------------------------------------------------------------------


def test_exactly_the_four_read_only_tools_exist():
    assert TOOL_NAMES == (
        "get_portfolio_summary",
        "analyze_portfolio_risk",
        "compare_with_benchmark",
        "simulate_reallocation",
    )


@pytest.mark.parametrize(
    "name",
    [
        "compose_answer",
        "delete_holdings",
        "add_holding",
        "run_sql",
        "exec",
        "",
        "GET_PORTFOLIO_SUMMARY",
        " get_portfolio_summary",
        "x" * 5000,
    ],
    ids=["compose", "delete", "add", "sql", "exec", "empty", "upper", "space", "huge"],
)
def test_an_unknown_tool_is_rejected_before_anything_is_read(name):
    registry = make_registry(None, None, get_holdings=_exploding_getter)

    result = registry.dispatch(name, {})

    _assert_structured_error(result, "UNKNOWN_TOOL")
    assert "get_portfolio_summary" in result.error.message


@pytest.mark.parametrize("name", [None, 5, ["get_portfolio_summary"]])
def test_a_tool_name_that_is_not_a_string_is_rejected(name):
    registry = make_registry(None, None, get_holdings=_exploding_getter)

    _assert_structured_error(registry.dispatch(name, {}), "UNKNOWN_TOOL")


# --- bad arguments --------------------------------------------------------------------------------

_GOOD_TRADE = {"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}
BAD_ARGS = [
    ("get_portfolio_summary", {"lookback": "3y"}),
    ("analyze_portfolio_risk", {"lookback": "2y"}),
    ("analyze_portfolio_risk", {"lookback": 3}),
    ("analyze_portfolio_risk", {"lookback": "3y", "extra": 1}),
    ("compare_with_benchmark", {"benchmark": "not a ticker!"}),
    ("compare_with_benchmark", {"benchmark": 5}),
    ("simulate_reallocation", {}),
    ("simulate_reallocation", {"trades": []}),
    ("simulate_reallocation", {"trades": "all of it"}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "shares": 5}]}),  # two amounts
    ("simulate_reallocation", {"trades": [{"sell_ticker": "A", "buy_ticker": "B"}]}),  # none
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": 1.5}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": 0}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": -0.5}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": True}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": float("nan")}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "fraction": None, "shares": -3}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "buy_ticker": "EVCO.DEMO"}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "sell_ticker": "1BAD"}]}),
    ("simulate_reallocation", {"trades": [{**_GOOD_TRADE, "unexpected": 1}]}),
    ("simulate_reallocation", {"trades": [_GOOD_TRADE], "lookback": "10y"}),
]


@pytest.mark.parametrize(("name", "args"), BAD_ARGS)
def test_bad_arguments_give_a_structured_error_without_touching_data(name, args):
    registry = make_registry(None, None, get_holdings=_exploding_getter)

    result = registry.dispatch(name, args)

    _assert_structured_error(result, "INVALID_ARGUMENTS")
    assert result.error.message.startswith(name)


@pytest.mark.parametrize("args", [[], "{}", 5, (("lookback", "3y"),)])
def test_arguments_that_are_not_an_object_are_rejected(args):
    registry = make_registry(None, None, get_holdings=_exploding_getter)

    _assert_structured_error(registry.dispatch("analyze_portfolio_risk", args), "INVALID_ARGUMENTS")


def test_a_validation_message_never_echoes_a_huge_value():
    registry = make_registry(None, None, get_holdings=_exploding_getter)
    trade = {**_GOOD_TRADE, "sell_ticker": "A" * 10_000}

    result = registry.dispatch("simulate_reallocation", {"trades": [trade]})

    _assert_structured_error(result, "INVALID_ARGUMENTS")


def test_missing_arguments_mean_no_arguments_for_the_tools_that_need_none(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)

    assert registry.dispatch("get_portfolio_summary").ok
    assert registry.dispatch("get_portfolio_summary", None).ok
    assert registry.dispatch("analyze_portfolio_risk").ok  # lookback defaults to 3y


def test_a_json_float_becomes_exactly_the_decimal_text_the_model_wrote():
    assert TradeArgs(sell_ticker="a", buy_ticker="b", fraction=0.5).to_trade().fraction == Decimal(
        "0.5"
    )
    # Decimal(0.1) would be 0.1000000000000000055511151231257827...
    assert TradeArgs(sell_ticker="a", buy_ticker="b", fraction=0.1).to_trade().fraction == Decimal(
        "0.1"
    )
    assert TradeArgs(sell_ticker="a", buy_ticker="b", dollars=2500.5).to_trade().dollars == Decimal(
        "2500.5"
    )
    assert TradeArgs(sell_ticker="a", buy_ticker="b", shares="10").to_trade().shares == 10


# --- no holdings ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "args"), ALL_FOUR)
def test_every_tool_reports_no_holdings_for_an_empty_portfolio(name, args, synthetic_service):
    registry = make_registry([], synthetic_service)

    _assert_structured_error(registry.dispatch(name, args), "NO_HOLDINGS")


# --- errors from the layers below -----------------------------------------------------------------


class _RaisingProvider:
    def __init__(self, error, only=None):
        self.error, self.only, self.inner = error, only, SyntheticProvider()

    def get_series(self, ticker, start, end):
        if self.only is None or ticker == self.only:
            raise self.error
        return self.inner.get_series(ticker, start, end)


@pytest.mark.parametrize("error", [ProviderUnavailable("down"), RateLimited("slow down")])
@pytest.mark.parametrize(("name", "args"), ALL_FOUR)
def test_a_provider_outage_with_no_cache_is_data_unavailable(
    name, args, error, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, make_service(_RaisingProvider(error)))

    _assert_structured_error(registry.dispatch(name, args), "DATA_UNAVAILABLE")


def test_a_ticker_the_provider_does_not_know_is_unknown_ticker(concentrated_holdings):
    service = make_service(_RaisingProvider(UnknownTicker("ZZZ"), only="BANK.DEMO"))
    registry = make_registry(concentrated_holdings, service)

    _assert_structured_error(registry.dispatch("get_portfolio_summary", {}), "UNKNOWN_TICKER")


def test_a_buy_ticker_the_validator_rejects_is_unknown_ticker(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    trade = {"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "AAPL"}

    result = registry.dispatch("simulate_reallocation", {"trades": [trade]})

    _assert_structured_error(result, "UNKNOWN_TICKER")
    assert "demo dataset" in result.error.message
    assert registry.scenarios_created == 0


def test_a_custom_benchmark_the_validator_rejects_is_unknown_ticker(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)

    result = registry.dispatch("compare_with_benchmark", {"benchmark": "QQQ"})

    _assert_structured_error(result, "UNKNOWN_TICKER")


class _RecordingValidator:
    def __init__(self):
        self.checked = []

    def check(self, ticker):
        self.checked.append(ticker)
        return None


def test_held_tickers_and_the_default_benchmark_are_not_revalidated(
    synthetic_service, concentrated_holdings
):
    validator = _RecordingValidator()
    registry = make_registry(concentrated_holdings, synthetic_service, validator=validator)

    registry.dispatch("compare_with_benchmark", {"benchmark": "IDX.DEMO", "lookback": "1y"})
    registry.dispatch("simulate_reallocation", HALF_EVCO)  # buys IDX.DEMO, which is held
    assert validator.checked == []

    registry.dispatch(
        "simulate_reallocation",
        {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "UTIL.DEMO"}]},
    )
    assert validator.checked == ["UTIL.DEMO"]


def test_selling_a_ticker_that_is_not_held_is_not_held(synthetic_service, concentrated_holdings):
    registry = make_registry(concentrated_holdings, synthetic_service)
    trade = {"sell_ticker": "GOLD.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}

    result = registry.dispatch("simulate_reallocation", {"trades": [trade]})

    _assert_structured_error(result, "NOT_HELD")
    assert "GOLD.DEMO" in result.error.message


def test_selling_more_than_is_held_is_invalid_amount(synthetic_service, concentrated_holdings):
    registry = make_registry(concentrated_holdings, synthetic_service)
    trade = {"sell_ticker": "EVCO.DEMO", "shares": 201, "buy_ticker": "IDX.DEMO"}

    _assert_structured_error(
        registry.dispatch("simulate_reallocation", {"trades": [trade]}), "INVALID_AMOUNT"
    )


class _ShortHistoryProvider:
    """Only the last 30 sessions exist, so there are not 60 returns to estimate risk from."""

    def get_series(self, ticker, start, end):
        sessions = consecutive_sessions(start, end)[-30:]
        closes = [10.0 + i * 0.01 for i in range(len(sessions))]
        frame = pd.DataFrame(
            {"close": closes, "adj_close": closes}, index=pd.DatetimeIndex(sessions)
        )
        return PriceSeries(ticker=ticker, source="fake", data=frame)


def test_too_little_history_is_insufficient_history_but_a_summary_still_works():
    holdings = [Holding(ticker="EVCO.DEMO", shares="10")]
    registry = make_registry(holdings, make_service(_ShortHistoryProvider()))

    assert registry.dispatch("get_portfolio_summary", {}).ok
    _assert_structured_error(
        registry.dispatch("analyze_portfolio_risk", {"lookback": "1y"}), "INSUFFICIENT_HISTORY"
    )
    _assert_structured_error(
        registry.dispatch("compare_with_benchmark", {"lookback": "1y"}), "INSUFFICIENT_HISTORY"
    )


def test_a_share_count_beyond_float64_is_a_calculation_error(synthetic_service):
    registry = make_registry(
        [Holding(ticker="EVCO.DEMO", shares="1" + "0" * 400)], synthetic_service
    )

    _assert_structured_error(registry.dispatch("get_portfolio_summary", {}), "CALCULATION_ERROR")


# --- the conversation-scoped scenario counter ----------------------------------------------------


def _scenario_ids(result):
    return set(result.scenarios)


def test_scenarios_are_numbered_in_order_within_one_registry(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    assert registry.scenarios_created == 0

    first = registry.dispatch("simulate_reallocation", HALF_EVCO)
    second = registry.dispatch("simulate_reallocation", QUARTER_EVCO)
    third = registry.dispatch("simulate_reallocation", HALF_EVCO)

    assert [_scenario_ids(r) for r in (first, second, third)] == [
        {"current", "realloc:1"},
        {"current", "realloc:2"},
        {"current", "realloc:3"},
    ]
    assert registry.scenarios_created == 3


def test_a_follow_up_result_refers_only_to_its_own_new_scenario(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    registry.dispatch("simulate_reallocation", HALF_EVCO)

    follow_up = registry.dispatch("simulate_reallocation", QUARTER_EVCO)

    assert {m.scenario_id for m in follow_up.fields.values()} == {"current", "realloc:2"}
    assert "realloc:1" not in json.dumps(follow_up.to_dict())
    # A different trade is a different scenario with a different hash.
    first = registry.dispatch("simulate_reallocation", HALF_EVCO)
    assert (
        follow_up.scenarios["realloc:2"].scenario_hash != first.scenarios["realloc:3"].scenario_hash
    )


def test_only_a_successful_simulation_uses_up_a_number(synthetic_service, concentrated_holdings):
    registry = make_registry(concentrated_holdings, synthetic_service)
    not_held = {"trades": [{"sell_ticker": "GOLD.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}]}
    oversell = {"trades": [{"sell_ticker": "EVCO.DEMO", "shares": 999, "buy_ticker": "IDX.DEMO"}]}
    unlisted = {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "AAPL"}]}

    assert not registry.dispatch("simulate_reallocation", not_held).ok
    assert not registry.dispatch("simulate_reallocation", oversell).ok
    assert not registry.dispatch("simulate_reallocation", unlisted).ok
    assert not registry.dispatch("simulate_reallocation", {"trades": []}).ok
    assert registry.scenarios_created == 0

    assert _scenario_ids(registry.dispatch("simulate_reallocation", HALF_EVCO)) == {
        "current",
        "realloc:1",
    }
    assert not registry.dispatch("simulate_reallocation", not_held).ok
    assert _scenario_ids(registry.dispatch("simulate_reallocation", QUARTER_EVCO)) == {
        "current",
        "realloc:2",
    }


def test_the_other_tools_never_use_up_a_number(synthetic_service, concentrated_holdings):
    registry = make_registry(concentrated_holdings, synthetic_service)
    for name, args in ALL_FOUR[:3] * 2:
        assert registry.dispatch(name, args).ok

    assert registry.scenarios_created == 0
    assert _scenario_ids(registry.dispatch("simulate_reallocation", HALF_EVCO)) == {
        "current",
        "realloc:1",
    }


def test_a_registry_with_no_calls_yet_starts_at_one_even_after_others_have_run(
    synthetic_service, concentrated_holdings
):
    busy = make_registry(concentrated_holdings, synthetic_service)
    for _ in range(3):
        busy.dispatch("simulate_reallocation", HALF_EVCO)

    fresh = make_registry(concentrated_holdings, synthetic_service)

    assert _scenario_ids(fresh.dispatch("simulate_reallocation", HALF_EVCO)) == {
        "current",
        "realloc:1",
    }


def test_two_registries_count_independently_even_when_interleaved(
    synthetic_service, concentrated_holdings
):
    a = make_registry(concentrated_holdings, synthetic_service)
    b = make_registry(concentrated_holdings, synthetic_service)

    a1 = a.dispatch("simulate_reallocation", HALF_EVCO)
    b1 = b.dispatch("simulate_reallocation", QUARTER_EVCO)
    a2 = a.dispatch("simulate_reallocation", QUARTER_EVCO)
    b2 = b.dispatch("simulate_reallocation", HALF_EVCO)
    a3 = a.dispatch("simulate_reallocation", HALF_EVCO)

    assert [_scenario_ids(r) - {"current"} for r in (a1, a2, a3)] == [
        {"realloc:1"},
        {"realloc:2"},
        {"realloc:3"},
    ]
    assert [_scenario_ids(r) - {"current"} for r in (b1, b2)] == [{"realloc:1"}, {"realloc:2"}]
    assert (a.scenarios_created, b.scenarios_created) == (3, 2)


def test_registries_over_different_portfolios_do_not_share_results_or_counters(
    synthetic_service, concentrated_holdings
):
    other_holdings = [
        Holding(ticker="EVCO.DEMO", shares="1"),
        Holding(ticker="BOND.DEMO", shares="1"),
    ]
    a = make_registry(concentrated_holdings, synthetic_service)
    b = make_registry(other_holdings, synthetic_service)

    ra = a.dispatch("simulate_reallocation", HALF_EVCO)
    rb = b.dispatch("simulate_reallocation", HALF_EVCO)

    assert ra.base_portfolio_hash != rb.base_portfolio_hash
    assert ra.results["before"]["total_value"] != rb.results["before"]["total_value"]
    assert _scenario_ids(ra) == _scenario_ids(rb) == {"current", "realloc:1"}


# --- saved holdings are never modified -----------------------------------------------------------


def _snapshot(store):
    return [h.model_dump() for h in store.list_holdings()]


def _stored(*pairs):
    store = SessionHoldingsStore()
    for ticker, shares in pairs:
        store.add_holding(Holding(ticker=ticker, shares=shares))
    return store


@pytest.mark.parametrize(("name", "args"), ALL_FOUR)
def test_no_tool_changes_the_saved_holdings(name, args, synthetic_service):
    store = _stored(("EVCO.DEMO", "200"), ("IDX.DEMO", "30"), ("BOND.DEMO", "15"))
    registry = make_registry(None, synthetic_service, get_holdings=store.list_holdings)
    before = _snapshot(store)

    result = registry.dispatch(name, args)

    assert result.ok
    assert _snapshot(store) == before


def test_selling_everything_in_a_simulation_leaves_the_saved_holdings_alone(synthetic_service):
    store = _stored(("EVCO.DEMO", "200"), ("IDX.DEMO", "30"))
    registry = make_registry(None, synthetic_service, get_holdings=store.list_holdings)
    before = _snapshot(store)
    sell_all = {"trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 1, "buy_ticker": "BOND.DEMO"}]}

    result = registry.dispatch("simulate_reallocation", sell_all)

    assert result.ok
    assert "EVCO.DEMO" not in result.results["after"]["weight"]
    assert _snapshot(store) == before
    assert [h.ticker for h in store.list_holdings()] == ["EVCO.DEMO", "IDX.DEMO"]


def test_failed_calls_do_not_change_the_saved_holdings_either(synthetic_service):
    store = _stored(("EVCO.DEMO", "200"), ("IDX.DEMO", "30"))
    registry = make_registry(None, synthetic_service, get_holdings=store.list_holdings)
    before = _snapshot(store)
    oversell = {"trades": [{"sell_ticker": "EVCO.DEMO", "shares": 999, "buy_ticker": "IDX.DEMO"}]}

    assert not registry.dispatch("simulate_reallocation", oversell).ok
    assert not registry.dispatch("analyze_portfolio_risk", {"lookback": "9y"}).ok

    assert _snapshot(store) == before


def test_the_holding_objects_handed_to_the_engine_are_not_mutated(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)
    before = [h.model_dump() for h in concentrated_holdings]

    for name, args in ALL_FOUR:
        registry.dispatch(name, args)

    assert [h.model_dump() for h in concentrated_holdings] == before


def test_the_base_hash_is_the_saved_holdings_and_a_simulation_has_its_own_hash(
    synthetic_service, concentrated_holdings
):
    registry = make_registry(concentrated_holdings, synthetic_service)

    summary = registry.dispatch("get_portfolio_summary", {})
    simulation = registry.dispatch("simulate_reallocation", HALF_EVCO)

    assert summary.base_portfolio_hash == simulation.base_portfolio_hash
    assert summary.scenarios["current"].scenario_hash == summary.base_portfolio_hash
    assert simulation.scenarios["current"].scenario_hash == simulation.base_portfolio_hash
    assert simulation.scenarios["realloc:1"].scenario_hash != simulation.base_portfolio_hash


def test_the_registry_reads_holdings_once_per_call_and_sees_later_changes(synthetic_service):
    store = _stored(("EVCO.DEMO", "200"))
    reads = []

    def getter():
        reads.append(1)
        return store.list_holdings()

    registry = make_registry(None, synthetic_service, get_holdings=getter)

    first = registry.dispatch("get_portfolio_summary", {})
    assert len(reads) == 1

    store.add_holding(Holding(ticker="BOND.DEMO", shares="5"))
    second = registry.dispatch("get_portfolio_summary", {})

    assert len(reads) == 2
    assert first.base_portfolio_hash != second.base_portfolio_hash  # the stale-result signal


def test_the_tools_get_no_way_to_write_holdings():
    # ToolDeps carries only a getter, so there is no repository or store to call.
    from dataclasses import fields

    from copilot.tools import ToolDeps

    assert {f.name for f in fields(ToolDeps)} == {
        "get_holdings",
        "service",
        "validator",
        "benchmark",
        "clock",
    }
    assert not hasattr(ToolRegistry, "add_holding")


# --- the tool definitions given to the model ------------------------------------------------------


def test_definitions_describe_the_four_tools_with_closed_object_schemas(
    synthetic_service, concentrated_holdings
):
    definitions = make_registry(concentrated_holdings, synthetic_service).definitions()

    assert [d["name"] for d in definitions] == list(TOOL_NAMES)
    for d in definitions:
        assert d["description"]
        schema = d["input_schema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
    by_name = {d["name"]: d["input_schema"] for d in definitions}
    assert by_name["get_portfolio_summary"]["properties"] == {}
    assert by_name["analyze_portfolio_risk"]["properties"]["lookback"]["enum"] == [
        "1y",
        "3y",
        "5y",
    ]
    assert by_name["simulate_reallocation"]["required"] == ["trades"]
    json.dumps(definitions)
