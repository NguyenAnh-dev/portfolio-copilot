"""The agent loop with a scripted fake client: real SDK `Message` objects, real tool envelopes on
synthetic prices, no network and no LLM."""

import copy
import json

import anthropic
import httpx2
import pytest
from tools_support import make_registry

from copilot.agent.loop import (
    ANSWERED,
    COMPOSE_ANSWER,
    DEADLINE_NOT_RUN,
    MAX_TOKENS,
    MODEL_ERROR,
    REFUSED,
    ROUND_LIMIT,
    TIMEOUT,
    VERIFICATION_FAILED,
    VERIFICATION_FALLBACK,
    answer,
    compose_answer_definition,
)
from copilot.agent.verifier import FIGURE_IN_PROSE, STALE_RESULT
from copilot.config import MissingApiKeyError, Settings
from copilot.domain import Holding
from copilot.engine.context import base_portfolio_hash
from copilot.tools.registry import TOOL_NAMES

SYSTEM = "Test system prompt."
QUESTION = [{"role": "user", "content": "Why is my portfolio so risky?"}]
RISK = ("analyze_portfolio_risk", {"lookback": "1y"})
SIMULATE = (
    "simulate_reallocation",
    {
        "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}],
        "lookback": "1y",
    },
)


def message(*blocks, stop_reason=None):
    if stop_reason is None:
        stop_reason = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    return anthropic.types.Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "fake",
            "content": list(blocks),
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
    )


def text(value):
    return {"type": "text", "text": value}


def use(tool_id, name, args):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": args}


def value_answer(tool_id, field, metric, scenario="current", explanation="Mainly [S1]."):
    statement = {
        "id": "S1",
        "kind": "value",
        "metric": metric,
        "source": {"tool_call_id": tool_id, "field": field, "scenario_id": scenario},
    }
    return {"statements": [statement], "explanation": explanation}


GOOD = value_answer("toolu_r", "annualized_volatility", "annualized_volatility")


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)
        self.options = []

    def with_options(self, **options):
        self.options.append(options)
        return self


class CountingRegistry:
    """Wraps a real registry and counts dispatches."""

    def __init__(self, registry):
        self.registry = registry
        self.dispatched = []

    def definitions(self):
        return self.registry.definitions()

    def dispatch(self, name, args=None):
        self.dispatched.append(name)
        return self.registry.dispatch(name, args)


@pytest.fixture
def registry(concentrated_holdings, synthetic_service):
    return CountingRegistry(make_registry(concentrated_holdings, synthetic_service))


@pytest.fixture
def current_hash(concentrated_holdings):
    return base_portfolio_hash(concentrated_holdings)


def run(script, registry, current_hash, **kwargs):
    client = FakeClient(script)
    turn = answer(
        QUESTION,
        current_hash,
        client=client,
        registry=registry,
        settings=Settings(model_name="test-model"),
        system=SYSTEM,
        **kwargs,
    )
    return turn, client.messages.requests


def tool_results_sent(request):
    """The tool_result blocks of the last user message of a request."""
    last = request["messages"][-1]
    assert last["role"] == "user"
    return [b for b in last["content"] if b["type"] == "tool_result"]


def assert_history_valid(turn):
    """Every tool_use in the transcript is answered by a tool_result in the next message."""
    for i, msg in enumerate(turn.messages):
        if msg["role"] != "assistant":
            continue
        ids = {b["id"] for b in msg["content"] if b["type"] == "tool_use"}
        if not ids:
            continue
        reply = turn.messages[i + 1]
        assert reply["role"] == "user"
        assert {b["tool_use_id"] for b in reply["content"]} == ids


# --- success ---------------------------------------------------------------------------------


def test_scripted_success_renders_verified_statements(
    registry, current_hash, concentrated_holdings
):
    saved = copy.deepcopy(concentrated_holdings)
    turn, requests = run(
        [
            message(text("Let me look."), use("toolu_r", *RISK)),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED and turn.verified
    assert turn.explanation == "Mainly [S1]."
    assert [s.id for s in turn.statements] == ["S1"]
    assert turn.statements[0].text.startswith("Annualized volatility, ")
    assert "risk window" in turn.statements[0].text
    assert turn.fallback_message is None and turn.results_table == ()
    assert [c.name for c in turn.tool_calls] == ["analyze_portfolio_risk"]
    assert turn.tool_calls[0].tool_call_id == "toolu_r" and turn.tool_calls[0].result.ok
    assert len(turn.reports) == 1 and turn.reports[0].ok
    assert registry.dispatched == ["analyze_portfolio_risk"]
    assert concentrated_holdings == saved
    assert_history_valid(turn)
    # the accepted compose_answer is closed too, so the history can continue
    assert turn.messages[-1]["content"][0]["tool_use_id"] == "toolu_c"
    assert len(requests) == 2


def test_requests_carry_model_limits_tools_and_the_tool_call_id(registry, current_hash):
    _, requests = run(
        [
            message(use("toolu_r", *RISK)),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
        request_timeout=30.0,
    )
    for request in requests:
        assert request["model"] == "test-model"
        assert request["max_tokens"] == MAX_TOKENS
        assert request["system"] == SYSTEM
        assert 0 < request["timeout"] <= 30.0
        assert "tool_choice" not in request
        assert [t["name"] for t in request["tools"]] == [*TOOL_NAMES, COMPOSE_ANSWER]
    first, second = requests
    assert first["messages"] == QUESTION
    (block,) = tool_results_sent(second)
    assert block["tool_use_id"] == "toolu_r" and "is_error" not in block
    envelope = json.loads(block["content"])
    assert envelope["tool_call_id"] == "toolu_r"
    assert envelope["ok"] is True and "annualized_volatility" in envelope["fields"]


def test_a_reallocation_change_statement_is_rendered(registry, current_hash):
    change = {
        "statements": [
            {
                "id": "S1",
                "kind": "change",
                "metric": "annualized_volatility",
                "from": {
                    "tool_call_id": "toolu_s",
                    "field": "before.annualized_volatility",
                    "scenario_id": "current",
                },
                "to": {
                    "tool_call_id": "toolu_s",
                    "field": "after.annualized_volatility",
                    "scenario_id": "realloc:1",
                },
            }
        ],
        "explanation": "Selling half moves volatility [S1].",
    }
    turn, _ = run(
        [message(use("toolu_s", *SIMULATE)), message(use("toolu_c", COMPOSE_ANSWER, change))],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    (statement,) = turn.statements
    assert statement.kind == "change" and statement.scenario_id == "realloc:1"
    assert "change:" in statement.text


def test_an_answer_with_no_statements_is_accepted(registry, current_hash):
    clarify = {"statements": [], "explanation": "How many shares would you like to sell?"}
    turn, requests = run([message(use("toolu_c", COMPOSE_ANSWER, clarify))], registry, current_hash)
    assert turn.outcome == ANSWERED and turn.statements == ()
    assert turn.tool_calls == () and registry.dispatched == []
    assert len(requests) == 1


def test_the_callers_messages_are_not_modified(registry, current_hash):
    before = copy.deepcopy(QUESTION)
    run(
        [message(use("toolu_r", *RISK)), message(use("toolu_c", COMPOSE_ANSWER, GOOD))],
        registry,
        current_hash,
    )
    assert QUESTION == before


# --- retry and fallback ----------------------------------------------------------------------


def test_one_retry_with_the_verifier_messages_then_success(registry, current_hash):
    bad = value_answer(
        "toolu_r", "annualized_volatility", "annualized_volatility", explanation="About 12% [S1]."
    )
    turn, requests = run(
        [
            message(use("toolu_r", *RISK)),
            message(use("toolu_c1", COMPOSE_ANSWER, bad)),
            message(use("toolu_c2", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    assert [r.ok for r in turn.reports] == [False, True]
    assert FIGURE_IN_PROSE in turn.reports[0].codes
    (retry,) = tool_results_sent(requests[2])
    assert retry["tool_use_id"] == "toolu_c1" and retry["is_error"] is True
    assert FIGURE_IN_PROSE in retry["content"]
    assert registry.dispatched == ["analyze_portfolio_risk"]  # the retry reuses the results


def test_scripted_double_failure_returns_the_fallback_results_table(registry, current_hash):
    bad = value_answer(
        "toolu_r", "annualized_volatility", "annualized_volatility", explanation="About 12% [S1]."
    )
    turn, requests = run(
        [
            message(use("toolu_r", *RISK)),
            message(use("toolu_c1", COMPOSE_ANSWER, bad)),
            message(use("toolu_c2", COMPOSE_ANSWER, bad)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == VERIFICATION_FAILED and not turn.verified
    assert turn.fallback_message == VERIFICATION_FALLBACK
    assert VERIFICATION_FALLBACK == (
        "I couldn't produce a verified explanation for this. Here are the verified results."
    )
    assert turn.statements == () and turn.explanation is None
    assert len(turn.reports) == 2 and not any(r.ok for r in turn.reports)
    assert len(requests) == 3  # one tool round, the answer, one retry; no third attempt

    # the table is every field of the risk result, rendered by the app
    risk = turn.tool_calls[0].result
    assert [s.tool_call_id for s in turn.results_table] == ["toolu_r"] * len(risk.fields)
    assert [s.metric for s in turn.results_table] == [m.metric for m in risk.fields.values()]
    assert all(s.kind == "value" for s in turn.results_table)
    assert turn.results_table[0].text.startswith("Annualized volatility, ")
    assert not any("12%" in s.text for s in turn.results_table)
    assert_history_valid(turn)


def test_plain_text_is_never_shown_and_counts_as_a_failed_answer(registry, current_hash):
    turn, requests = run(
        [message(text("Your volatility is 31.2%.")), message(text("It is 31.2%."))],
        registry,
        current_hash,
    )
    assert turn.outcome == VERIFICATION_FAILED
    assert turn.explanation is None and turn.statements == ()
    assert turn.results_table == ()  # no tool ran, so there is nothing verified to show
    nudge = requests[1]["messages"][-1]
    assert nudge["role"] == "user" and COMPOSE_ANSWER in nudge["content"]


def test_compose_answer_sent_with_a_data_tool_is_rejected(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_r", *RISK), use("toolu_c1", COMPOSE_ANSWER, GOOD)),
            message(use("toolu_c2", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    assert len(turn.reports) == 1  # the early answer was not verified
    blocks = {b["tool_use_id"]: b for b in tool_results_sent(requests[1])}
    assert set(blocks) == {"toolu_r", "toolu_c1"}
    assert blocks["toolu_c1"]["is_error"] is True and "alone" in blocks["toolu_c1"]["content"]
    assert "is_error" not in blocks["toolu_r"]
    assert_history_valid(turn)


def test_stale_results_are_rejected_and_left_out_of_the_table(registry):
    # the saved holdings changed after the turn began: every result has the old base hash
    turn, _ = run(
        [
            message(use("toolu_r", *RISK)),
            message(use("toolu_c1", COMPOSE_ANSWER, GOOD)),
            message(use("toolu_c2", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        "f" * 64,
    )
    assert turn.outcome == VERIFICATION_FAILED
    assert all(STALE_RESULT in r.codes for r in turn.reports)
    assert turn.results_table == ()


def test_a_tool_failure_goes_back_to_the_model_as_an_error(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_x", "delete_holdings", {})),
            message(use("toolu_r", *RISK)),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    (block,) = tool_results_sent(requests[1])
    assert block["is_error"] is True
    assert json.loads(block["content"])["error"]["code"] == "UNKNOWN_TOOL"
    assert not turn.tool_calls[0].result.ok


# --- limits ----------------------------------------------------------------------------------


def test_the_round_limit_ends_the_turn_with_the_fallback(registry, current_hash):
    script = [message(use(f"toolu_{i}", "get_portfolio_summary", {})) for i in range(6)]
    turn, requests = run(script, registry, current_hash, max_tool_rounds=5)
    assert turn.outcome == ROUND_LIMIT
    assert registry.dispatched == ["get_portfolio_summary"] * 5
    assert len(requests) == 6
    assert turn.results_table  # the five summaries are still shown, rendered by the app
    assert_history_valid(turn)
    assert turn.messages[-1]["content"][0]["is_error"] is True


def test_the_turn_deadline_ends_the_turn_with_the_fallback(registry, current_hash):
    now = [0.0]

    class SlowMessages(FakeMessages):
        def create(self, **kwargs):
            now[0] += 70.0
            return super().create(**kwargs)

    client = FakeClient([])
    client.messages = SlowMessages(
        [message(use("toolu_r", *RISK)), message(use("toolu_c", COMPOSE_ANSWER, GOOD))]
    )
    turn = answer(
        QUESTION,
        current_hash,
        client=client,
        registry=registry,
        settings=Settings(),
        system=SYSTEM,
        request_timeout=60.0,
        turn_timeout=100.0,
        clock=lambda: now[0],
    )
    first, second = client.messages.requests
    assert first["timeout"] == pytest.approx(60.0)
    assert second["timeout"] == pytest.approx(30.0)  # only the time left in the deadline
    assert turn.outcome == TIMEOUT  # the second response arrived at 140s; approved change

    now[0] = 0.0
    client.messages = SlowMessages([message(use("toolu_r", *RISK))])
    turn = answer(
        QUESTION,
        current_hash,
        client=client,
        registry=registry,
        settings=Settings(),
        system=SYSTEM,
        turn_timeout=50.0,
        clock=lambda: now[0],
    )
    assert turn.outcome == TIMEOUT
    assert len(client.messages.requests) == 1
    assert turn.results_table == ()  # it arrived at 70s, after the deadline, and was discarded


def _request():
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (anthropic.APITimeoutError(request=_request()), TIMEOUT),
        (anthropic.APIConnectionError(request=_request()), MODEL_ERROR),
    ],
)
def test_api_errors_end_the_turn_with_the_fallback(registry, current_hash, error, outcome):
    turn, _ = run([message(use("toolu_r", *RISK)), error], registry, current_hash)
    assert turn.outcome == outcome
    assert turn.fallback_message and turn.explanation is None
    assert turn.results_table


def test_a_refusal_ends_the_turn_with_the_fallback(registry, current_hash):
    turn, _ = run([message(text(""), stop_reason="refusal")], registry, current_hash)
    assert turn.outcome == REFUSED and turn.explanation is None


# --- review: citation lookup, retry budget, fallback, pairing ---------------------------------


def test_citations_resolve_only_against_this_turns_results(registry, current_hash):
    first, _ = run(
        [message(use("toolu_r", *RISK)), message(use("toolu_c", COMPOSE_ANSWER, GOOD))],
        registry,
        current_hash,
    )
    assert first.outcome == ANSWERED
    history = [*QUESTION, *first.messages, {"role": "user", "content": "And now?"}]

    # the old result is fresh by base hash and visible in the history, but it is not this turn's
    client = FakeClient(
        [
            message(use("toolu_c2", COMPOSE_ANSWER, GOOD)),
            message(use("toolu_r2", *RISK)),
            message(
                use(
                    "toolu_c3",
                    COMPOSE_ANSWER,
                    value_answer("toolu_r2", "annualized_volatility", "annualized_volatility"),
                )
            ),
        ]
    )
    second = answer(
        history,
        current_hash,
        client=client,
        registry=registry,
        settings=Settings(),
        system=SYSTEM,
    )
    assert second.reports[0].codes == ["UNKNOWN_TOOL_CALL"]
    assert second.outcome == ANSWERED  # re-running the tool makes the citation valid
    assert second.statements[0].tool_call_id == "toolu_r2"
    assert [c.tool_call_id for c in second.tool_calls] == ["toolu_r2"]


def _failure(kind, n):
    bad = value_answer(
        "toolu_r", "annualized_volatility", "annualized_volatility", explanation="12% [S1]."
    )
    return {
        "plain_text": message(text("It is risky.")),
        "verifier": message(use(f"toolu_v{n}", COMPOSE_ANSWER, bad)),
        "mixed": message(use(f"toolu_m{n}", *RISK), use(f"toolu_mc{n}", COMPOSE_ANSWER, GOOD)),
        "two_answers": message(
            use(f"toolu_a{n}", COMPOSE_ANSWER, GOOD), use(f"toolu_b{n}", COMPOSE_ANSWER, GOOD)
        ),
    }[kind]


KINDS = ("plain_text", "verifier", "mixed", "two_answers")


@pytest.mark.parametrize("second", KINDS)
@pytest.mark.parametrize("first", KINDS)
def test_every_kind_of_failed_answer_shares_one_retry(registry, current_hash, first, second):
    client = FakeClient(
        [
            message(use("toolu_r", *RISK)),
            _failure(first, 1),
            _failure(second, 2),
            message(use("toolu_never", COMPOSE_ANSWER, GOOD)),
        ]
    )
    turn = answer(
        QUESTION, current_hash, client=client, registry=registry, settings=Settings(), system=SYSTEM
    )
    assert turn.outcome == VERIFICATION_FAILED
    assert turn.fallback_message == VERIFICATION_FALLBACK
    assert len(client.messages.requests) == 3  # no third answer is ever requested
    assert len(client.messages.script) == 1
    assert turn.explanation is None and turn.statements == ()
    assert_history_valid(turn)


def test_two_compose_answers_in_one_response_are_both_rejected(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_r", *RISK)),
            _failure("two_answers", 1),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    assert len(turn.reports) == 1  # neither of the pair was verified
    blocks = tool_results_sent(requests[2])
    assert {b["tool_use_id"] for b in blocks} == {"toolu_a1", "toolu_b1"}
    assert all(b["is_error"] is True and "alone" in b["content"] for b in blocks)


def test_the_fallback_table_follows_the_base_hash_rule(concentrated_holdings, synthetic_service):
    holdings = list(concentrated_holdings)
    registry = make_registry(holdings, synthetic_service, get_holdings=lambda: holdings)
    edited = [Holding(ticker="EVCO.DEMO", shares="100"), *holdings[1:]]

    class EditingMessages(FakeMessages):
        def create(self, **kwargs):
            if len(self.requests) == 1:  # the saved holdings are edited after the first call
                holdings[:] = edited
            return super().create(**kwargs)

    bad = message(use("toolu_c", COMPOSE_ANSWER, {"statements": [], "explanation": "12%."}))
    client = FakeClient([])
    client.messages = EditingMessages(
        [
            message(use("toolu_old", *RISK)),
            message(use("toolu_x", "simulate_reallocation", {"trades": [], "lookback": "1y"})),
            message(use("toolu_s", *SIMULATE)),
            bad,
            bad,
        ]
    )
    turn = answer(
        QUESTION,
        base_portfolio_hash(edited),
        client=client,
        registry=registry,
        settings=Settings(),
        system=SYSTEM,
    )
    assert turn.outcome == VERIFICATION_FAILED
    old, failed, what_if = (c.result for c in turn.tool_calls)
    assert old.ok and old.base_portfolio_hash == base_portfolio_hash(concentrated_holdings)
    assert not failed.ok
    # a what-if has its own scenario hash but the current base hash, so it is fresh
    assert what_if.ok and what_if.base_portfolio_hash == base_portfolio_hash(edited)
    assert what_if.scenarios["realloc:1"].scenario_hash != what_if.base_portfolio_hash
    # only the fresh result appears: the stale one and the failed one are left out
    assert {s.tool_call_id for s in turn.results_table} == {"toolu_s"}
    assert len(turn.results_table) == len(what_if.fields)


def test_the_fallback_table_is_empty_when_every_tool_call_failed(registry, current_hash):
    turn, _ = run(
        [
            message(use("toolu_x", "analyze_portfolio_risk", {"lookback": "10y"})),
            message(text("Sorry.")),
            message(text("Sorry.")),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == VERIFICATION_FAILED
    assert not turn.tool_calls[0].result.ok
    assert turn.results_table == ()


TERMINAL_SCRIPTS = {
    ANSWERED: [message(use("toolu_r", *RISK)), message(use("toolu_c", COMPOSE_ANSWER, GOOD))],
    VERIFICATION_FAILED: [
        message(use("toolu_r", *RISK)),
        _failure("mixed", 1),
        _failure("two_answers", 2),
    ],
    ROUND_LIMIT: [
        message(use(f"toolu_{i}", "get_portfolio_summary", {}), use(f"toolu_k{i}", *RISK))
        for i in range(6)
    ],
    REFUSED: [
        message(use("toolu_r", *RISK)),
        message(use("toolu_late", *RISK), stop_reason="refusal"),
    ],
    TIMEOUT: [message(use("toolu_r", *RISK)), anthropic.APITimeoutError(request=_request())],
    MODEL_ERROR: [message(use("toolu_r", *RISK)), anthropic.APIConnectionError(request=_request())],
}


@pytest.mark.parametrize("outcome", list(TERMINAL_SCRIPTS))
def test_every_terminal_path_pairs_every_tool_use(registry, current_hash, outcome):
    turn, _ = run(list(TERMINAL_SCRIPTS[outcome]), registry, current_hash)
    assert turn.outcome == outcome
    assert_history_valid(turn)
    last = turn.messages[-1]
    assert last["role"] == "user" or not any(b["type"] == "tool_use" for b in last["content"])


def test_unrun_tool_calls_are_closed_as_errors_and_never_dispatched(registry, current_hash):
    turn, _ = run(list(TERMINAL_SCRIPTS[REFUSED]), registry, current_hash)
    assert registry.dispatched == ["analyze_portfolio_risk"]
    (block,) = turn.messages[-1]["content"]
    assert block["tool_use_id"] == "toolu_late" and block["is_error"] is True


# --- review: deadline and SDK retries, through the real SDK over a mocked transport ----------


def sdk_client(handler):
    """A real SDK client (default `max_retries=2`) whose HTTP layer is `handler`; no network."""
    return anthropic.Anthropic(
        api_key="test-key",
        base_url="http://anthropic.test",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )


def wire(*blocks, stop_reason=None):
    return httpx2.Response(200, json=message(*blocks, stop_reason=stop_reason).to_dict())


def run_sdk(handler, registry, current_hash, **kwargs):
    return answer(
        QUESTION,
        current_hash,
        client=sdk_client(handler),
        registry=registry,
        settings=Settings(model_name="test-model"),
        system=SYSTEM,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("status", "error_type"), [(500, "api_error"), (529, "overloaded_error"), (429, "rate_limit")]
)
def test_a_retryable_http_error_is_one_attempt_not_three(
    registry, current_hash, status, error_type
):
    attempts = []

    def handler(request):
        attempts.append(request)
        body = {"type": "error", "error": {"type": error_type, "message": "synthetic"}}
        return httpx2.Response(status, json=body, headers={"retry-after": "30"})

    turn = run_sdk(handler, registry, current_hash)
    assert len(attempts) == 1  # the SDK default would retry twice, sleeping in between
    assert turn.outcome == MODEL_ERROR
    assert turn.messages == []


def test_a_transport_timeout_is_one_attempt_and_gives_the_timeout_fallback(registry, current_hash):
    attempts = []

    def handler(request):
        attempts.append(request)
        if len(attempts) == 1:
            return wire(use("toolu_r", *RISK))
        raise httpx2.ReadTimeout("synthetic timeout", request=request)

    turn = run_sdk(handler, registry, current_hash)
    assert len(attempts) == 2  # the risk round, then one timed-out attempt
    assert turn.outcome == TIMEOUT
    assert turn.fallback_message and turn.explanation is None
    assert {s.tool_call_id for s in turn.results_table} == {"toolu_r"}
    assert_history_valid(turn)


def test_the_transport_receives_only_the_time_left_in_the_deadline(registry, current_hash):
    now = [0.0]
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"])
        now[0] += 75.0  # each call takes 75 seconds of the 120-second turn
        if len(timeouts) == 1:
            return wire(use("toolu_r", *RISK))
        return wire(use("toolu_c", COMPOSE_ANSWER, GOOD))

    run_sdk(
        handler,
        registry,
        current_hash,
        request_timeout=60.0,
        turn_timeout=120.0,
        clock=lambda: now[0],
    )
    assert [t["read"] for t in timeouts] == [pytest.approx(60.0), pytest.approx(45.0)]
    assert all(set(t.values()) == {t["read"]} for t in timeouts)  # connect, write and pool too


@pytest.mark.parametrize(
    "late",
    [
        ("toolu_late", "get_portfolio_summary", {}),
        ("toolu_late", COMPOSE_ANSWER, GOOD),
    ],
)
def test_a_response_that_arrives_after_the_deadline_is_discarded(registry, current_hash, late):
    now = [0.0]
    sent = []

    def handler(request):
        sent.append(request)
        if len(sent) == 1:
            now[0] = 10.0
            return wire(use("toolu_r", *RISK))
        now[0] = 125.0  # past the 120-second deadline, despite each phase's timeout
        return wire(use(*late))

    turn = run_sdk(handler, registry, current_hash, clock=lambda: now[0])
    assert turn.outcome == TIMEOUT
    assert registry.dispatched == ["analyze_portfolio_risk"]  # the late call was never run
    assert len(turn.reports) == 0  # nor was a late answer verified
    assert turn.explanation is None and turn.statements == ()
    assert {s.tool_call_id for s in turn.results_table} == {"toolu_r"}
    assert not any(
        b.get("id") == "toolu_late" for m in turn.messages for b in m["content"]
    )  # the late response is not in the saved history
    assert_history_valid(turn)


@pytest.mark.parametrize("with_answer", [False, True])
def test_the_deadline_is_checked_before_each_tool_call_of_one_response(
    registry, current_hash, with_answer
):
    now = [0.0]

    class SlowRegistry(CountingRegistry):
        def dispatch(self, name, args=None):
            result = super().dispatch(name, args)
            now[0] = 150.0  # the first call uses up the rest of the 100-second turn
            return result

    slow = SlowRegistry(registry.registry)
    uses = [
        use("toolu_1", *RISK),
        use("toolu_2", "get_portfolio_summary", {}),
        use("toolu_3", *SIMULATE),
    ]
    if with_answer:
        uses.append(use("toolu_4", COMPOSE_ANSWER, GOOD))
    client = FakeClient([message(*uses), message(use("toolu_never", COMPOSE_ANSWER, GOOD))])
    turn = answer(
        QUESTION,
        current_hash,
        client=client,
        registry=slow,
        settings=Settings(),
        system=SYSTEM,
        turn_timeout=100.0,
        clock=lambda: now[0],
    )
    assert turn.outcome == TIMEOUT
    assert slow.dispatched == ["analyze_portfolio_risk"]  # the later calls never ran
    assert len(client.messages.requests) == 1
    assert turn.reports == () and turn.explanation is None
    assert [c.tool_call_id for c in turn.tool_calls] == ["toolu_1"]

    # every call of the response is answered once, in order: the real result or "not run"
    results = turn.messages[-1]["content"]
    assert [b["tool_use_id"] for b in results] == [u["id"] for u in uses]
    done, *unrun = results
    assert "is_error" not in done
    envelope = json.loads(done["content"])
    assert envelope["tool_call_id"] == "toolu_1" and envelope["ok"] is True
    assert all(b["is_error"] is True and b["content"] == DEADLINE_NOT_RUN for b in unrun)
    assert_history_valid(turn)

    # the completed result is fresh, so the fallback shows it; nothing else
    assert {s.tool_call_id for s in turn.results_table} == {"toolu_1"}


def test_a_full_turn_through_the_real_sdk_keeps_a_valid_history(registry, current_hash):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        if len(sent) == 1:
            return wire(use("toolu_r", *RISK))
        return wire(use("toolu_c", COMPOSE_ANSWER, GOOD))

    turn = run_sdk(handler, registry, current_hash)
    assert turn.outcome == ANSWERED
    assert_history_valid(turn)
    # the history the next request would send is exactly what the API received
    assert sent[1]["messages"] == [*QUESTION, *turn.messages[:2]]


# --- review: incomplete responses are never executed -----------------------------------------


def test_a_data_tool_call_cut_off_at_max_tokens_is_not_run(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_cut", "analyze_portfolio_risk", {}), stop_reason="max_tokens"),
            message(use("toolu_r", *RISK)),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    assert registry.dispatched == ["analyze_portfolio_risk"]  # only the complete call
    assert [c.tool_call_id for c in turn.tool_calls] == ["toolu_r"]
    (block,) = tool_results_sent(requests[1])
    assert block["tool_use_id"] == "toolu_cut" and block["is_error"] is True
    assert "incomplete" in block["content"] and "max_tokens" in block["content"]
    assert_history_valid(turn)


def test_a_compose_answer_cut_off_at_max_tokens_is_not_verified(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_r", *RISK)),
            message(use("toolu_cut", COMPOSE_ANSWER, GOOD), stop_reason="max_tokens"),
            message(use("toolu_c", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == ANSWERED
    assert len(turn.reports) == 1  # the cut-off answer was never verified, even though it parses
    assert len(requests) == 3
    (cut,) = tool_results_sent(requests[2])
    assert cut["tool_use_id"] == "toolu_cut" and cut["is_error"] is True
    assert turn.messages[-1]["content"][0]["tool_use_id"] == "toolu_c"  # the one accepted
    assert_history_valid(turn)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "pause_turn", "stop_sequence", "end_turn"])
def test_tool_calls_run_only_from_a_tool_use_response(registry, current_hash, stop_reason):
    turn, requests = run(
        [
            message(use("toolu_a", *RISK), stop_reason=stop_reason),
            message(
                use("toolu_b", *RISK),
                use("toolu_bc", COMPOSE_ANSWER, GOOD),
                stop_reason=stop_reason,
            ),
            message(use("toolu_never", *RISK)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == VERIFICATION_FAILED  # two incomplete responses use the one retry
    assert registry.dispatched == [] and turn.tool_calls == () and turn.reports == ()
    assert len(requests) == 2
    assert turn.results_table == ()
    assert_history_valid(turn)


def test_truncation_shares_the_retry_budget_with_verifier_failures(registry, current_hash):
    turn, requests = run(
        [
            message(use("toolu_r", *RISK)),
            _failure("verifier", 1),
            message(use("toolu_cut", COMPOSE_ANSWER, GOOD), stop_reason="max_tokens"),
            message(use("toolu_never", COMPOSE_ANSWER, GOOD)),
        ],
        registry,
        current_hash,
    )
    assert turn.outcome == VERIFICATION_FAILED
    assert len(requests) == 3 and len(turn.reports) == 1
    assert_history_valid(turn)


def test_a_truncated_wire_response_with_partial_input_is_not_run(registry, current_hash):
    def handler(request):
        body = message(use("toolu_cut", "simulate_reallocation", {}), stop_reason="max_tokens")
        return httpx2.Response(200, json=body.to_dict())

    turn = run_sdk(handler, registry, current_hash)
    assert turn.outcome == VERIFICATION_FAILED
    assert registry.dispatched == []
    assert_history_valid(turn)


# --- definitions and client ------------------------------------------------------------------


def test_compose_answer_definition_uses_the_wire_names():
    definition = compose_answer_definition()
    assert definition["name"] == COMPOSE_ANSWER
    schema = json.dumps(definition["input_schema"])
    assert "discriminator" not in schema
    assert '"from"' in schema and '"from_"' not in schema


def test_make_client_needs_an_api_key():
    from copilot.agent.client import make_client

    with pytest.raises(MissingApiKeyError):
        make_client(Settings(anthropic_api_key=None))
    client = make_client(Settings(anthropic_api_key="sk-test-not-a-real-key"))
    assert isinstance(client, anthropic.Anthropic)
