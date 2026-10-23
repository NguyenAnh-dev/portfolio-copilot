"""The agent loop (PLAN section 7; section 5, "Application interfaces").

`answer(messages, current_base_portfolio_hash, ...) -> AgentTurn` runs one question: the model may
call the four read-only data tools, then submits its answer through `compose_answer`. The answer
is checked by `verify`; on failure the model gets the verifier's messages once (one retry), and if
the retry also fails the turn ends with the fallback: the verified results table, never the
model's text.

Tool call ids. A statement cites a result by the SDK's own `tool_use` id, which is copied into the
tool result the model reads as `tool_call_id`. An id only identifies a result: it says which
result a statement points at, never whether that result may still be used. Citations are looked
up in this turn's results only, so an id from an earlier question (still visible in the history)
is reported as `UNKNOWN_TOOL_CALL`; the model must run the tool again.

Freshness follows the base-hash rule alone (PLAN section 5): a result is usable only while its
`base_portfolio_hash` equals `current_base_portfolio_hash`, whatever its id or scenario. A
mismatch is `STALE_RESULT` in `verify`, and stale results are left out of the fallback table.

Attempts. These share one budget of failed answers (at most `MAX_ANSWER_ATTEMPTS`, so one retry
in total, whichever kinds of failure occur):
a `compose_answer` that fails `verify`; a `compose_answer` sent together with other tool calls (it
was written before their results existed); a reply with no tool call at all; and an incomplete
response. Plain text is never shown, so the model cannot bypass the statements; `tool_choice` is
left at "auto" because forced tool use is rejected by some models and `model_name` is
configurable.

Incomplete responses. Tool calls are run, and an answer verified, only from a response whose
`stop_reason` is "tool_use". A response cut off at `max_tokens` (or stopped for any other reason)
can carry a tool call with partial input; its tool calls are answered with errors and never run.

Limits. At most `MAX_TOOL_ROUNDS` responses may call data tools, every request has `max_tokens`
and a timeout no longer than the time left in the turn's deadline, and the deadline is checked
before and after each request and before each data-tool call. When it passes between the tool
calls of one response, the calls already run keep their real results, every call not yet run
(a `compose_answer` included) gets a "not run" error result, and the turn ends with `TIMEOUT`.
Each request is one HTTP attempt: the SDK's own retries are
switched off (`max_retries=0`), because each retry would get the full timeout again and sleep
between attempts, running past the deadline. The SDK timeout bounds each phase of a request
(connect, each read), not its total, so a response can still finish late; one that arrives after
the deadline is discarded unread (nothing in it is run, verified or kept in the history) and the
turn ends with the `TIMEOUT` fallback. Reaching a limit, a refusal or an API error ends the turn
with the fallback and an outcome code.

History. `AgentTurn.messages` is this turn's transcript (the assistant responses and the tool
results), ready to append to the conversation. Every `tool_use` gets a `tool_result` on every
path, including an accepted `compose_answer` and tool calls left unrun when the turn ends (round
limit, refusal), so the history is always valid for the next request.

The fallback table holds one app-built value statement per citable field of each successful,
fresh tool result of this turn, rendered by `render_statements`, so it passes the same checks and
uses the same wording as a verified statement. Nothing in it comes from the model.

Logging. One line per model call, tool call and verification, with names, ids, codes and token
counts only: never the API key, the conversation or the tool results.
"""

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

import anthropic

from copilot.agent.render import RenderedStatement, render_statements
from copilot.agent.statements import ComposeAnswer, FieldRef, ValueStatement
from copilot.agent.verifier import VerificationReport, check_statement, verify
from copilot.agent.wording import WordingFlag, lint_wording
from copilot.config import Settings
from copilot.tools.envelope import ToolResult
from copilot.tools.registry import ToolRegistry

logger = logging.getLogger("copilot.agent")

COMPOSE_ANSWER = "compose_answer"
MAX_TOOL_ROUNDS = 5
MAX_ANSWER_ATTEMPTS = 2  # the first answer and one retry
MAX_TOKENS = 4096
REQUEST_TIMEOUT_SECONDS = 60.0
TURN_TIMEOUT_SECONDS = 120.0

ANSWERED = "answered"
VERIFICATION_FAILED = "verification_failed"
ROUND_LIMIT = "round_limit"
TIMEOUT = "timeout"
REFUSED = "refused"
MODEL_ERROR = "model_error"

DEADLINE_NOT_RUN = "Not run: the turn's deadline passed before this call."

VERIFICATION_FALLBACK = (
    "I couldn't produce a verified explanation for this. Here are the verified results."
)
FALLBACK_MESSAGES = {
    VERIFICATION_FAILED: VERIFICATION_FALLBACK,
    ROUND_LIMIT: "This question needed more tool calls than allowed. "
    "Here are the verified results so far.",
    TIMEOUT: "The assistant took too long to answer. Here are the verified results so far.",
    REFUSED: "The assistant declined this request. Here are the verified results so far.",
    MODEL_ERROR: "The assistant is unavailable right now. Here are the verified results so far.",
}

COMPOSE_DESCRIPTION = (
    "Submit the final answer. Every figure must be a statement pointing at a field of a tool "
    "result from this question (its tool_call_id, the field path and the field's scenario_id); "
    "the app renders the figures. The explanation refers to statements as [S1], [S2] and must "
    "not contain percent, currency or decimal figures. Call this alone, after reading the tool "
    "results."
)


def _strip_discriminator(schema: object) -> object:
    # pydantic's "discriminator" is not a JSON Schema keyword; `verify` enforces the union anyway
    if isinstance(schema, dict):
        return {k: _strip_discriminator(v) for k, v in schema.items() if k != "discriminator"}
    if isinstance(schema, list):
        return [_strip_discriminator(v) for v in schema]
    return schema


def compose_answer_definition() -> dict:
    return {
        "name": COMPOSE_ANSWER,
        "description": COMPOSE_DESCRIPTION,
        "input_schema": _strip_discriminator(ComposeAnswer.model_json_schema(by_alias=True)),
    }


@dataclass(frozen=True)
class ToolCall:
    tool_call_id: str
    name: str
    args: object
    result: ToolResult


@dataclass(frozen=True)
class AgentTurn:
    outcome: str
    statements: tuple[RenderedStatement, ...] = ()
    explanation: str | None = None
    fallback_message: str | None = None
    results_table: tuple[RenderedStatement, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    reports: tuple[VerificationReport, ...] = ()
    wording_flags: tuple[WordingFlag, ...] = ()
    messages: list[dict] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.outcome == ANSWERED


def results_table(
    tool_results: Mapping[str, ToolResult], current_base_portfolio_hash: str
) -> tuple[RenderedStatement, ...]:
    """Every citable field of every successful, fresh result, as app-built value statements."""
    statements = []
    for call_id, result in tool_results.items():
        if not result.ok or result.base_portfolio_hash != current_base_portfolio_hash:
            continue
        for path, meta in result.fields.items():
            statement = ValueStatement(
                id=f"S{len(statements) + 1}",
                kind="value",
                metric=meta.metric,
                source=FieldRef(tool_call_id=call_id, field=path, scenario_id=meta.scenario_id),
            )
            errors, _ = check_statement(statement, tool_results)
            if not errors:
                statements.append(statement)
    if not statements:
        return ()
    return render_statements(ComposeAnswer(statements=statements, explanation="-"), tool_results)


def _tool_result_block(tool_use_id: str, content: str, is_error: bool = False) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


def _close_open_tool_uses(transcript: list[dict], reason: str) -> None:
    """Answer the last assistant message's tool calls with errors if nothing answered them."""
    if not transcript or transcript[-1]["role"] != "assistant":
        return
    ids = [b["id"] for b in transcript[-1]["content"] if b.get("type") == "tool_use"]
    if ids:
        transcript.append(
            {
                "role": "user",
                "content": [_tool_result_block(i, reason, is_error=True) for i in ids],
            }
        )


def _retry_message(report: VerificationReport) -> str:
    problems = "\n".join(f"- {e.code}: {e.message}" for e in report.errors[:10])
    more = f"\n(and {len(report.errors) - 10} more)" if len(report.errors) > 10 else ""
    return (
        "The answer was rejected by the verifier. Fix every problem and call compose_answer "
        f"again.\n{problems}{more}"
    )


def answer(
    messages: Sequence[dict],
    current_base_portfolio_hash: str,
    *,
    client: anthropic.Anthropic,
    registry: ToolRegistry,
    settings: Settings,
    system: str,
    max_tool_rounds: int = MAX_TOOL_ROUNDS,
    max_tokens: int = MAX_TOKENS,
    request_timeout: float = REQUEST_TIMEOUT_SECONDS,
    turn_timeout: float = TURN_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> AgentTurn:
    """Answer the conversation's last user message. `messages` is the conversation so far, in
    Messages API form; it is not modified."""
    tools = [*registry.definitions(), compose_answer_definition()]
    deadline = clock() + turn_timeout
    transcript: list[dict] = []
    tool_results: dict[str, ToolResult] = {}
    calls: list[ToolCall] = []
    reports: list[VerificationReport] = []
    rounds = attempts = 0

    def finish(outcome: str) -> AgentTurn:
        _close_open_tool_uses(transcript, f"Not run: the turn ended ({outcome}).")
        logger.info("agent turn outcome=%s tool_calls=%d", outcome, len(calls))
        return AgentTurn(
            outcome=outcome,
            fallback_message=FALLBACK_MESSAGES[outcome],
            results_table=results_table(tool_results, current_base_portfolio_hash),
            tool_calls=tuple(calls),
            reports=tuple(reports),
            messages=transcript,
        )

    def failed_attempt() -> bool:
        """Count a failed answer; True when no retry is left."""
        nonlocal attempts
        attempts += 1
        return attempts >= MAX_ANSWER_ATTEMPTS

    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            return finish(TIMEOUT)
        try:
            response = client.with_options(max_retries=0).messages.create(
                model=settings.model_name,
                max_tokens=max_tokens,
                system=system,
                tools=tools,
                messages=[*messages, *transcript],
                timeout=min(request_timeout, remaining),
            )
        except anthropic.APITimeoutError:
            logger.warning("agent model call timed out")
            return finish(TIMEOUT)
        except anthropic.APIError as exc:
            logger.warning("agent model call failed: %s", type(exc).__name__)
            return finish(MODEL_ERROR)
        if deadline - clock() <= 0:
            logger.warning("agent model response arrived after the deadline; discarded")
            return finish(TIMEOUT)
        logger.info(
            "agent model call stop_reason=%s input_tokens=%s output_tokens=%s",
            response.stop_reason,
            response.usage.input_tokens,
            response.usage.output_tokens,
        )
        transcript.append(
            {"role": "assistant", "content": [block.to_dict() for block in response.content]}
        )
        if response.stop_reason == "refusal":
            return finish(REFUSED)

        uses = [block for block in response.content if block.type == "tool_use"]
        if not uses:
            if failed_attempt():
                return finish(VERIFICATION_FAILED)
            transcript.append(
                {
                    "role": "user",
                    "content": "Answer only by calling compose_answer; plain text is not shown.",
                }
            )
            continue

        if response.stop_reason != "tool_use":
            logger.warning("agent incomplete response stop_reason=%s", response.stop_reason)
            _close_open_tool_uses(
                transcript,
                f"Not run: the response was incomplete (stop_reason {response.stop_reason}). "
                "Send complete, shorter tool calls.",
            )
            if failed_attempt():
                return finish(VERIFICATION_FAILED)
            continue

        composes = [use for use in uses if use.name == COMPOSE_ANSWER]
        data_uses = [use for use in uses if use.name != COMPOSE_ANSWER]
        if data_uses:
            if rounds >= max_tool_rounds:
                return finish(ROUND_LIMIT)
            rounds += 1

        blocks = []
        answered: dict[str, dict] = {}
        for use in data_uses:
            if deadline - clock() <= 0:
                logger.warning("agent deadline passed before tool call id=%s", use.id)
                transcript.append(
                    {
                        "role": "user",
                        "content": [
                            answered.get(u.id)
                            or _tool_result_block(u.id, DEADLINE_NOT_RUN, is_error=True)
                            for u in uses
                        ],
                    }
                )
                return finish(TIMEOUT)
            result = registry.dispatch(use.name, use.input)
            logger.info(
                "agent tool call id=%s name=%s ok=%s error=%s",
                use.id,
                use.name,
                result.ok,
                None if result.error is None else result.error.code,
            )
            tool_results[use.id] = result
            calls.append(ToolCall(use.id, use.name, use.input, result))
            content = json.dumps({"tool_call_id": use.id, **result.to_dict()})
            answered[use.id] = _tool_result_block(use.id, content, is_error=not result.ok)
            blocks.append(answered[use.id])

        if composes and (data_uses or len(composes) > 1):
            for use in composes:
                blocks.append(
                    _tool_result_block(
                        use.id,
                        "Rejected: call compose_answer alone, after reading the tool results.",
                        is_error=True,
                    )
                )
            transcript.append({"role": "user", "content": blocks})
            if failed_attempt():
                return finish(VERIFICATION_FAILED)
            continue

        if not composes:
            transcript.append({"role": "user", "content": blocks})
            continue

        compose = composes[0]
        report = verify(compose.input, tool_results, current_base_portfolio_hash)
        reports.append(report)
        logger.info("agent verification ok=%s codes=%s", report.ok, ",".join(report.codes))
        if report.ok:
            transcript.append(
                {"role": "user", "content": [_tool_result_block(compose.id, "Accepted.")]}
            )
            statements = render_statements(report.answer, tool_results)
            flags = tuple(lint_wording(report.answer.explanation, statements))
            if flags:
                logger.info("agent wording flags=%s", ",".join(f.code for f in flags))
            return AgentTurn(
                outcome=ANSWERED,
                statements=statements,
                explanation=report.answer.explanation,
                tool_calls=tuple(calls),
                reports=tuple(reports),
                wording_flags=flags,
                messages=transcript,
            )
        transcript.append(
            {
                "role": "user",
                "content": [_tool_result_block(compose.id, _retry_message(report), is_error=True)],
            }
        )
        if failed_attempt():
            return finish(VERIFICATION_FAILED)
