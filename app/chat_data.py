"""Chat tab data: one conversation, its history, and the tables built from tool results.
UI-independent: no Streamlit import.

Before/after tables. Every successful, fresh `simulate_reallocation` call of a turn gets a table in
the What-if tab's column layout, whatever the model cites or writes. Each row is the same
`ChangeStatement` a model could have composed (`before.<field>` in "current", `after.<field>` in
the call's own scenario), run through the verifier's `check_statement` and formatted with the
renderer's `format_value` / `format_change`, so the structural rules (same tool call, same context,
metric, unit and window kind, two different scenarios) and the rounding are the ones verified
statements use. A value the engine could not compute is `null` in the result and shows as
"n/a"; it is never filled in. A result whose `base_portfolio_hash` is not the current saved
holdings' is left out and counted, so a table never shows figures for holdings that were edited.
"""

import html
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal

import anthropic

from copilot.agent.loop import AgentTurn, ToolCall, answer
from copilot.agent.prompts import SYSTEM_PROMPT
from copilot.agent.render import format_change, format_value
from copilot.agent.statements import ChangeStatement, FieldRef
from copilot.agent.verifier import check_statement
from copilot.config import Settings
from copilot.db.protocol import HoldingsStorage
from copilot.engine.analysis import CURRENT
from copilot.engine.context import AnalysisContext, base_portfolio_hash
from copilot.market_data.service import MarketDataService
from copilot.tools import ToolDeps, ToolRegistry, ToolResult
from copilot.validation import TickerValidator
from overview_data import benchmark_for_mode
from risk_data import CONCENTRATION_NOTE, NEGATIVE_RC_NOTE, NOT_AVAILABLE

SIMULATE_TOOL = "simulate_reallocation"

COMPARE_COLUMNS = ["Metric", "Before", "After", "Change", "Computed on"]

# (label, field name under before./after., window kind), in the What-if tab's row order.
TABLE_ROWS = (
    ("Portfolio value", "total_value", "valuation"),
    ("Annualized volatility", "annualized_volatility", "risk"),
    ("Total return", "total_return", "performance"),
    ("Annualized return", "annualized_return", "performance"),
    ("Max drawdown", "max_drawdown", "performance"),
    ("Largest position", "largest_weight", "valuation"),
    ("Effective number of positions", "effective_positions", "valuation"),
)

STALE_NOTICE = (
    "Your holdings changed after the answers marked stale below. Their figures describe the "
    "earlier holdings. Ask again to re-run the analysis on the current holdings."
)
STALE_TABLES_NOTE = (
    "{n} earlier scenario result(s) are not shown because they were computed on holdings that "
    "have since changed."
)

HOLDINGS_CHANGED_NOTE = (
    "Note from the app: the user's saved holdings changed since earlier answers in this "
    "conversation. Figures in earlier messages and tool results describe the previous holdings "
    "and are stale. Call the tools again on the current holdings before citing any figure."
)

_CONCENTRATION_METRICS = frozenset({"largest_weight", "top3_weight", "hhi", "effective_positions"})
_CONCENTRATION_PREFIXES = ("weight.", "risk_contribution.")

_EXACT = Context(prec=2000, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class TableRow:
    metric: str
    before: str
    after: str
    change: str
    basis: str


@dataclass(frozen=True)
class ReallocationTable:
    tool_call_id: str
    scenario_id: str
    title: str
    trade_lines: tuple[str, ...]
    rows: tuple[TableRow, ...]
    notes: tuple[str, ...]  # windows, provenance, assumptions, scenario ids and hashes
    warnings: tuple[str, ...]  # the engine's own warnings, as written
    problems: tuple[str, ...]  # a row that failed a structural check for a reason other than null


@dataclass(frozen=True)
class ChatEntry:
    question: str
    turn: AgentTurn
    base_portfolio_hash: str  # the saved holdings this answer was computed on
    tables: tuple[ReallocationTable, ...]
    stale_tables: int  # reallocation results left out because their holdings had changed
    number: int = 1  # 1-based position in the conversation; makes citation targets unique


@dataclass
class Conversation:
    """One chat's registry (it numbers scenarios), API history and displayed entries."""

    registry: ToolRegistry
    history: list[dict] = field(default_factory=list)
    entries: list[ChatEntry] = field(default_factory=list)


def new_conversation(
    storage: HoldingsStorage,
    app_mode: str,
    service: MarketDataService,
    validator: TickerValidator,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Conversation:
    """The tools get a holdings getter and never the repository, so a chat cannot write holdings."""
    deps = ToolDeps(
        get_holdings=lambda: tuple(storage.list_holdings()),
        service=service,
        validator=validator,
        benchmark=benchmark_for_mode(app_mode),
        clock=clock,
    )
    return Conversation(registry=ToolRegistry(deps))


def _with_question(history: Sequence[dict], question: str) -> list[dict]:
    """The history plus the new question. A finished turn ends on a user message (the
    `compose_answer` result), so the question joins it as a text block."""
    messages = [dict(m) for m in history]
    block = {"type": "text", "text": question}
    if messages and messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
        messages[-1] = {"role": "user", "content": [*messages[-1]["content"], block]}
    else:
        messages.append({"role": "user", "content": question})
    return messages


def ask(
    conversation: Conversation,
    question: str,
    storage: HoldingsStorage,
    *,
    client: anthropic.Anthropic,
    settings: Settings,
) -> ChatEntry:
    """Answer one question on the current saved holdings and record it in the conversation."""
    current_hash = base_portfolio_hash(storage.list_holdings())
    messages = _with_question(conversation.history, question)
    system = SYSTEM_PROMPT
    if any_stale(conversation, current_hash):
        system = f"{SYSTEM_PROMPT}\n\n{HOLDINGS_CHANGED_NOTE}"
    turn = answer(
        messages,
        current_hash,
        client=client,
        registry=conversation.registry,
        settings=settings,
        system=system,
    )
    tables, stale = reallocation_tables(turn.tool_calls, current_hash)
    entry = ChatEntry(question, turn, current_hash, tables, stale, len(conversation.entries) + 1)
    conversation.history = [*messages, *turn.messages]
    conversation.entries.append(entry)
    return entry


def is_stale(entry: ChatEntry, current_hash: str) -> bool:
    return entry.base_portfolio_hash != current_hash


def any_stale(conversation: Conversation, current_hash: str) -> bool:
    return any(is_stale(e, current_hash) for e in conversation.entries)


def _after_scenario(result: ToolResult) -> str | None:
    others = [s for s in result.scenarios if s != CURRENT]
    return others[0] if CURRENT in result.scenarios and len(others) == 1 else None


def _basis(context: AnalysisContext, kind: str) -> str:
    if kind == "risk":
        w = context.risk_window
        return f"risk window {w.start} – {w.end} ({w.observations:,} daily returns)"
    if kind == "performance":
        w = context.performance_window
        if w is None:
            return "performance window unavailable"
        return f"performance window {w.start} – {w.end} ({w.sessions:,} sessions)"
    return f"raw close on {context.valuation_session}"


def _row(
    call_id: str, result: ToolResult, after_id: str, label: str, name: str, kind: str
) -> tuple[TableRow, str | None]:
    """One row from a single tool call, or an "n/a" row (and the reason, unless it is a plain
    null) when the verifier's structural checks do not pass."""
    statement = ChangeStatement(
        id="S1",
        kind="change",
        metric=name,
        **{
            "from": FieldRef(tool_call_id=call_id, field=f"before.{name}", scenario_id=CURRENT),
            "to": FieldRef(tool_call_id=call_id, field=f"after.{name}", scenario_id=after_id),
        },
    )
    errors, resolved = check_statement(statement, {call_id: result})
    basis = _basis(result.context, kind)
    if errors:
        reason = None
        if any(e.code != "NULL_FIELD" for e in errors):
            reason = f"{label}: " + "; ".join(f"{e.code}" for e in errors)
        return TableRow(label, NOT_AVAILABLE, NOT_AVAILABLE, NOT_AVAILABLE, basis), reason
    before, after = resolved
    unit = after.meta.unit
    exact = _EXACT.subtract(Decimal(after.value), Decimal(before.value))
    return (
        TableRow(
            label,
            format_value(before.value, before.meta.unit),
            format_value(after.value, unit),
            format_change(exact, unit),
            basis,
        ),
        None,
    )


def _trade_lines(result: ToolResult) -> tuple[str, ...]:
    lines = []
    session = result.context.valuation_session
    for index, trade in enumerate(result.results.get("trades", [])):
        needed = ("shares_sold", "sell_price", "proceeds", "shares_bought", "buy_price")
        figures = {n: trade.get(n) for n in needed if f"trades.{index}.{n}" in result.fields}
        if len(figures) != len(needed):
            continue
        units = {n: result.fields[f"trades.{index}.{n}"].unit for n in needed}
        shown = {n: format_value(figures[n], units[n]) for n in needed}
        lines.append(
            f"Sell {shown['shares_sold']} {trade.get('sell_ticker')} at {shown['sell_price']} = "
            f"{shown['proceeds']}; buy {shown['shares_bought']} {trade.get('buy_ticker')} at "
            f"{shown['buy_price']} (raw close, {session})."
        )
    return tuple(lines)


def _notes(result: ToolResult) -> tuple[str, ...]:
    context = result.context
    sources = "; ".join(sorted({d.source for d in context.data_version}))
    fetched = sorted({d.fetched_at.astimezone(UTC).date() for d in context.data_version})
    dates = (
        fetched[0].isoformat()
        if len(fetched) == 1
        else f"{fetched[0].isoformat()} to {fetched[-1].isoformat()}"
    )
    scenarios = " · ".join(
        f"{sid} {info.scenario_hash[:12]} ({info.label})" for sid, info in result.scenarios.items()
    )
    return (
        f"Valuation session {context.valuation_session} · Data: {sources} · Data version {dates}.",
        *context.assumptions,
        f"Scenarios: {scenarios} · context {context.context_id}.",
    )


def reallocation_tables(
    tool_calls: Sequence[ToolCall], current_hash: str
) -> tuple[tuple[ReallocationTable, ...], int]:
    """A table for each successful, fresh `simulate_reallocation` call in call order, and how many
    otherwise-successful ones were left out as stale. Nothing here reads the model's answer."""
    tables = []
    stale = 0
    for call in tool_calls:
        result = call.result
        if call.name != SIMULATE_TOOL or not result.ok or result.context is None:
            continue
        if result.base_portfolio_hash != current_hash:
            stale += 1
            continue
        after_id = _after_scenario(result)
        if after_id is None:
            continue
        rows, problems = [], []
        for label, name, kind in TABLE_ROWS:
            row, problem = _row(call.tool_call_id, result, after_id, label, name, kind)
            rows.append(row)
            if problem:
                problems.append(problem)
        scenario_name = result.scenarios[after_id].label
        tables.append(
            ReallocationTable(
                tool_call_id=call.tool_call_id,
                scenario_id=after_id,
                title=f"{scenario_name} ({after_id})",
                trade_lines=_trade_lines(result),
                rows=tuple(rows),
                notes=_notes(result),
                warnings=tuple(f"{w.code}: {w.message}" for w in result.warnings),
                problems=tuple(problems),
            )
        )
    return tuple(tables), stale


def tool_summary(call: ToolCall) -> dict:
    """What the "Show tool results" expander shows for one call."""
    return {"tool_call_id": call.tool_call_id, "tool": call.name, "arguments": call.args} | (
        call.result.to_dict()
    )


def markdown_safe(text: str) -> str:
    """Streamlit markdown reads a pair of dollar signs as math; escape them."""
    return text.replace("$", "\\$")


def statement_anchor(entry_number: int, statement_id: str) -> str:
    """The link target of one statement. Statement ids restart at S1 in every answer, so the
    target carries the answer's number."""
    return f"chat-{entry_number}-{statement_id.lower()}"


def statement_markdown(statement, entry_number: int) -> str:
    """One statement line with its link target. The only raw HTML is the app-built anchor; the
    statement text is HTML-escaped first."""
    anchor = statement_anchor(entry_number, statement.id)
    body = markdown_safe(html.escape(statement.text, quote=False))
    return f'<span id="{anchor}"></span>**{statement.id}** · {body}'


def explanation_markdown(explanation: str, entry_number: int) -> str:
    """The model's explanation with each [S#] label linked to that answer's own statement. The
    text is rendered as plain markdown (no raw HTML)."""
    return re.sub(
        r"\[(S\d+)\]",
        lambda m: f"**[{m[1]}](#{statement_anchor(entry_number, m[1])})**",
        markdown_safe(explanation),
    )


def disclosures(entry: ChatEntry) -> tuple[str, ...]:
    """The position-concentration and negative-risk-contribution notes for what this answer
    shows: its statements (or fallback results table) and before/after tables. They depend on the
    displayed figures only, never on the explanation."""
    turn = entry.turn
    shown = turn.statements if turn.verified else turn.results_table
    concentration = bool(entry.tables) or any(
        s.metric in _CONCENTRATION_METRICS or s.metric.startswith(_CONCENTRATION_PREFIXES)
        for s in shown
    )
    negative = any(
        s.metric.startswith("risk_contribution.")
        and any(v is not None and v < 0 for v in (s.value, s.from_value))
        for s in shown
    )
    notes = []
    if concentration:
        notes.append(CONCENTRATION_NOTE)
    if negative:
        notes.append(NEGATIVE_RC_NOTE)
    return tuple(notes)
