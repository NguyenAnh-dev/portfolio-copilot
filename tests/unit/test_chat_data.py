"""The Chat tab's data layer: before/after tables built from tool results, and the conversation.

Synthetic data only; the model is a scripted fake client. The table tests run on hand-built tool
results with figures worked out by hand, so no table value is copied from the code under test.
"""

from agent_support import BASE, OTHER_BASE, SCENARIO_HASH, make_context, make_result
from test_agent_loop import FakeClient, message, text, use
from tools_support import TOOLS_NOW, make_service

import chat_data
from chat_data import (
    HOLDINGS_CHANGED_NOTE,
    ChatEntry,
    any_stale,
    ask,
    disclosures,
    explanation_markdown,
    is_stale,
    markdown_safe,
    new_conversation,
    reallocation_tables,
    statement_anchor,
    statement_markdown,
)
from copilot.agent.loop import ANSWERED, COMPOSE_ANSWER, VERIFICATION_FAILED, AgentTurn, ToolCall
from copilot.agent.prompts import SYSTEM_PROMPT
from copilot.agent.render import RenderedStatement
from copilot.config import Settings
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from copilot.engine.analysis import CURRENT
from copilot.engine.context import base_portfolio_hash
from copilot.market_data.synthetic_provider import SyntheticProvider
from copilot.tools.envelope import ScenarioInfo, ToolResult
from copilot.tools.field_metadata import FieldCollector
from copilot.tools.handlers import CURRENT_LABEL, REALLOCATION_LABEL
from copilot.validation import DemoTickerValidator
from risk_data import CONCENTRATION_NOTE, NEGATIVE_RC_NOTE

RISK_BASIS = "risk window 2023-10-02 – 2026-10-20 (750 daily returns)"
PERF_BASIS = "performance window 2023-09-29 – 2026-10-20 (751 sessions)"
VALUATION_BASIS = "raw close on 2026-10-20"

# metric, unit, window kind, before value, after value
FIGURES = {
    "total_value": ("usd", "valuation", 6250.0, 6250.0),
    "annualized_volatility": ("pct", "risk", 0.312, 0.248),
    "total_return": ("pct", "performance", 0.10, 0.12),
    "annualized_return": ("pct", "performance", 0.03, 0.035),
    "max_drawdown": ("pct", "performance", -0.25, -0.20),
    "largest_weight": ("pct", "valuation", 0.4, 0.2),
    "effective_positions": ("positions", "valuation", 1.47, 2.777),
}


def simulation(*, number=1, base=BASE, omit=(), nulls=(), figures=None):
    """A `simulate_reallocation`-shaped result with every table field, minus `omit`, with `nulls`
    unavailable (null, no metadata)."""
    sid = f"realloc:{number}"
    rows = []
    for name, (unit, kind, before, after) in (figures or FIGURES).items():
        if name in omit:
            continue
        for side, scenario, value in (("before", CURRENT, before), ("after", sid, after)):
            if name not in nulls:
                rows.append(((side, name), value, name, unit, scenario, kind))
    return make_result(
        rows,
        scenarios={
            CURRENT: ScenarioInfo(base, CURRENT_LABEL),
            sid: ScenarioInfo(SCENARIO_HASH, REALLOCATION_LABEL),
        },
        base=base,
        nulls=[(side, name) for name in nulls for side in ("before", "after")],
    )


def call(call_id, result, name="simulate_reallocation"):
    return ToolCall(call_id, name, {}, result)


def by_label(table):
    return {r.metric: r for r in table.rows}


# --- the table, from the tool result alone ---------------------------------------------------


def test_rows_are_hand_worked_in_the_what_if_column_layout():
    tables, stale = reallocation_tables([call("t1", simulation())], BASE)
    assert stale == 0 and len(tables) == 1
    rows = by_label(tables[0])
    assert list(rows) == [
        "Portfolio value",
        "Annualized volatility",
        "Total return",
        "Annualized return",
        "Max drawdown",
        "Largest position",
        "Effective number of positions",
    ]
    expected = {
        "Portfolio value": ("$6,250.00", "$6,250.00", "$0.00", VALUATION_BASIS),
        # 0.248 - 0.312 = -0.064, shown in points
        "Annualized volatility": ("31.2%", "24.8%", "−6.4 percentage points", RISK_BASIS),
        "Total return": ("10.0%", "12.0%", "+2.0 percentage points", PERF_BASIS),
        "Annualized return": ("3.0%", "3.5%", "+0.5 percentage points", PERF_BASIS),
        # a drawdown that shrinks from -25% to -20% is a positive change
        "Max drawdown": ("−25.0%", "−20.0%", "+5.0 percentage points", PERF_BASIS),
        "Largest position": ("40.0%", "20.0%", "−20.0 percentage points", VALUATION_BASIS),
        # 2.777 - 1.47 = 1.307
        "Effective number of positions": ("1.47", "2.78", "+1.31", VALUATION_BASIS),
    }
    for label, (before, after, change, basis) in expected.items():
        row = rows[label]
        assert (row.before, row.after, row.change, row.basis) == (before, after, change, basis)
    assert tables[0].problems == ()
    assert tables[0].scenario_id == "realloc:1"
    assert "realloc:1" in tables[0].title


def test_provenance_notes_come_from_the_result_context():
    (table,), _ = reallocation_tables([call("t1", simulation())], BASE)
    notes = " ".join(table.notes)
    assert "Valuation session 2026-10-20" in notes
    assert "Synthetic" in notes
    assert "No fees, taxes or slippage." in table.notes
    assert "realloc:1" in notes and SCENARIO_HASH[:12] in notes
    assert make_context().context_id in notes


def test_two_simulations_get_two_tables_in_call_order_with_their_own_scenarios():
    second = simulation(
        number=2, figures={**FIGURES, "annualized_volatility": ("pct", "risk", 0.312, 0.2)}
    )
    tables, stale = reallocation_tables([call("t1", simulation()), call("t2", second)], BASE)
    assert stale == 0
    assert [t.scenario_id for t in tables] == ["realloc:1", "realloc:2"]
    assert [t.tool_call_id for t in tables] == ["t1", "t2"]
    assert by_label(tables[0])["Annualized volatility"].after == "24.8%"
    assert by_label(tables[1])["Annualized volatility"].after == "20.0%"
    assert by_label(tables[1])["Annualized volatility"].change == "−11.2 percentage points"


def test_unavailable_metrics_show_na_and_are_never_filled_in():
    result = simulation(nulls=("total_return", "annualized_return"))
    (table,), _ = reallocation_tables([call("t1", result)], BASE)
    rows = by_label(table)
    for label in ("Total return", "Annualized return"):
        assert (rows[label].before, rows[label].after, rows[label].change) == ("n/a",) * 3
    assert rows["Max drawdown"].after == "−20.0%"
    assert rows["Annualized volatility"].after == "24.8%"
    assert table.problems == ()  # a null is expected, not a fault


def test_a_row_that_fails_a_structural_check_is_na_and_reported():
    result = simulation(omit=("largest_weight",))
    (table,), _ = reallocation_tables([call("t1", result)], BASE)
    row = by_label(table)["Largest position"]
    assert (row.before, row.after, row.change) == ("n/a",) * 3
    assert len(table.problems) == 1 and "UNKNOWN_FIELD" in table.problems[0]
    assert by_label(table)["Annualized volatility"].after == "24.8%"


def test_a_missing_performance_window_marks_the_performance_basis_unavailable():
    context = make_context(performance=None)
    result = make_result(
        [],
        scenarios={
            CURRENT: ScenarioInfo(BASE, CURRENT_LABEL),
            "realloc:1": ScenarioInfo(SCENARIO_HASH, REALLOCATION_LABEL),
        },
        context=context,
        nulls=[(s, "max_drawdown") for s in ("before", "after")],
    )
    (table,), _ = reallocation_tables([call("t1", result)], BASE)
    row = by_label(table)["Max drawdown"]
    assert row.after == "n/a" and row.basis == "performance window unavailable"


def test_a_stale_result_is_left_out_and_counted_but_a_fresh_one_still_shows():
    stale_call = call("t1", simulation(base=OTHER_BASE))
    fresh_call = call("t2", simulation(number=2))
    tables, stale = reallocation_tables([stale_call, fresh_call], BASE)
    assert stale == 1
    assert [t.scenario_id for t in tables] == ["realloc:2"]


def test_failed_results_and_other_tools_make_no_table():
    failed = ToolResult.failure("NOT_HELD", "no such holding")
    other = call("t3", simulation(), name="analyze_portfolio_risk")
    tables, stale = reallocation_tables([call("t1", failed), other], BASE)
    assert tables == () and stale == 0


def test_the_trade_line_is_built_from_the_results_trade_fields():
    result = simulation()
    rows = [
        (("trades", 0, "shares_sold"), 100.0, "trade.0.shares_sold", "shares", "realloc:1"),
        (("trades", 0, "sell_price"), 10.0, "trade.0.sell_price", "usd", "realloc:1"),
        (("trades", 0, "proceeds"), 1000.0, "trade.0.proceeds", "usd", "realloc:1"),
        (("trades", 0, "shares_bought"), 50.0, "trade.0.shares_bought", "shares", "realloc:1"),
        (("trades", 0, "buy_price"), 20.0, "trade.0.buy_price", "usd", "realloc:1"),
    ]
    collector = FieldCollector()
    for path, value, metric, unit, sid in rows:
        collector.add(
            path, value, metric=metric, unit=unit, scenario_id=sid, window_kind="valuation"
        )
    collector.add_text(("trades", 0, "sell_ticker"), "EVCO.DEMO")
    collector.add_text(("trades", 0, "buy_ticker"), "IDX.DEMO")
    result = ToolResult(
        ok=True,
        base_portfolio_hash=BASE,
        context=result.context,
        scenarios=result.scenarios,
        results={**result.results, **collector.results},
        fields={**result.fields, **collector.fields},
    )
    (table,), _ = reallocation_tables([call("t1", result)], BASE)
    assert table.trade_lines == (
        "Sell 100 EVCO.DEMO at $10.00 = $1,000.00; buy 50 IDX.DEMO at $20.00 "
        "(raw close, 2026-10-20).",
    )


# --- text helpers ----------------------------------------------------------------------------


def test_dollar_signs_are_escaped_and_statement_labels_emphasized():
    assert markdown_safe("a $1 and $2") == "a \\$1 and \\$2"
    assert explanation_markdown("Lower [S1], less [S12].", 3) == (
        "Lower **[S1](#chat-3-s1)**, less **[S12](#chat-3-s12)**."
    )


# --- the conversation, with the real tools on synthetic prices and a scripted model ------------

SIMULATE = {
    "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.5, "buy_ticker": "IDX.DEMO"}],
    "lookback": "1y",
}
SIMULATE_AGAIN = {
    "trades": [{"sell_ticker": "EVCO.DEMO", "fraction": 0.25, "buy_ticker": "IDX.DEMO"}],
    "lookback": "1y",
}
SETTINGS = Settings(model_name="test-model")


def make_store(concentrated_holdings):
    store = SessionHoldingsStore()
    for holding in concentrated_holdings:
        store.add_holding(holding)
    return store


def conversation_for(store):
    return new_conversation(
        store, "demo", make_service(SyntheticProvider()), DemoTickerValidator(), lambda: TOOLS_NOW
    )


def compose_value(call_id, field, metric, scenario="current"):
    return {
        "statements": [
            {
                "id": "S1",
                "kind": "value",
                "metric": metric,
                "source": {"tool_call_id": call_id, "field": field, "scenario_id": scenario},
            }
        ],
        "explanation": "Mainly [S1].",
    }


def test_the_table_does_not_depend_on_what_the_model_cites(concentrated_holdings):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    client = FakeClient(
        [
            message(use("toolu_s", "simulate_reallocation", SIMULATE)),
            # cites an unrelated field, not the reallocation at all
            message(
                use(
                    "toolu_c",
                    COMPOSE_ANSWER,
                    compose_value("toolu_s", "before.max_drawdown", "max_drawdown"),
                )
            ),
        ]
    )
    entry = ask(
        conversation, "What if I sell half of EVCO?", store, client=client, settings=SETTINGS
    )
    assert entry.turn.verified
    assert [s.id for s in entry.turn.statements] == ["S1"]
    (table,) = entry.tables
    assert len(table.rows) == 7 and table.scenario_id == "realloc:1"
    result = entry.turn.tool_calls[0].result
    assert table.rows[1].before.endswith("%")
    # the volatility row equals the engine's own before/after pair, rounded once for display
    before = result.results["before"]["annualized_volatility"]
    after = result.results["after"]["annualized_volatility"]
    assert table.rows[1].before == f"{before * 100:.1f}%"
    assert table.rows[1].after == f"{after * 100:.1f}%"


def test_the_table_is_shown_when_verification_fails_and_the_fallback_is_used(
    concentrated_holdings,
):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    plain = message(text("It would be about 12% safer."))
    client = FakeClient([message(use("toolu_s", "simulate_reallocation", SIMULATE)), plain, plain])
    entry = ask(
        conversation, "What if I sell half of EVCO?", store, client=client, settings=SETTINGS
    )
    assert not entry.turn.verified and entry.turn.statements == ()
    assert len(entry.tables) == 1
    assert entry.tables[0].rows[1].change.endswith("percentage points")


def test_two_simulations_in_one_turn_make_two_tables(concentrated_holdings):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    client = FakeClient(
        [
            message(
                use("toolu_1", "simulate_reallocation", SIMULATE),
                use("toolu_2", "simulate_reallocation", SIMULATE_AGAIN),
            ),
            message(
                use(
                    "toolu_c",
                    COMPOSE_ANSWER,
                    compose_value("toolu_1", "before.max_drawdown", "max_drawdown"),
                )
            ),
        ]
    )
    entry = ask(conversation, "Compare two trades", store, client=client, settings=SETTINGS)
    assert [t.scenario_id for t in entry.tables] == ["realloc:1", "realloc:2"]
    assert entry.tables[0].rows != entry.tables[1].rows


def test_a_holdings_edit_makes_earlier_entries_stale_and_the_next_answer_reruns_tools(
    concentrated_holdings,
):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    first_hash = base_portfolio_hash(store.list_holdings())
    first_client = FakeClient(
        [
            message(use("toolu_s", "simulate_reallocation", SIMULATE)),
            message(
                use(
                    "toolu_c",
                    COMPOSE_ANSWER,
                    compose_value("toolu_s", "before.max_drawdown", "max_drawdown"),
                )
            ),
        ]
    )
    first = ask(conversation, "Sell half?", store, client=first_client, settings=SETTINGS)
    assert first.base_portfolio_hash == first_hash
    assert not any_stale(conversation, first_hash)

    edited = store.list_holdings()[0]
    store.update_holding(Holding(id=edited.id, ticker=edited.ticker, shares="201"))
    new_hash = base_portfolio_hash(store.list_holdings())
    assert new_hash != first_hash
    assert is_stale(first, new_hash) and any_stale(conversation, new_hash)

    second_client = FakeClient(
        [
            message(use("toolu_s2", "simulate_reallocation", SIMULATE)),
            message(
                use(
                    "toolu_c2",
                    COMPOSE_ANSWER,
                    compose_value("toolu_s2", "before.max_drawdown", "max_drawdown"),
                )
            ),
        ]
    )
    second = ask(conversation, "And now?", store, client=second_client, settings=SETTINGS)
    assert second.base_portfolio_hash == new_hash
    assert [c.name for c in second.turn.tool_calls] == ["simulate_reallocation"]
    assert second.turn.tool_calls[0].result.base_portfolio_hash == new_hash
    (table,) = second.tables
    # a follow-up never reuses an earlier scenario's id
    assert table.scenario_id == "realloc:2"
    assert not is_stale(second, new_hash)
    assert is_stale(first, new_hash)  # the old entry keeps its own hash
    assert len(conversation.entries) == 2


def test_history_carries_earlier_turns_and_merges_the_new_question(concentrated_holdings):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    answer = message(
        use("toolu_s", "simulate_reallocation", SIMULATE),
    )
    compose = message(
        use(
            "toolu_c",
            COMPOSE_ANSWER,
            compose_value("toolu_s", "before.max_drawdown", "max_drawdown"),
        )
    )
    ask(conversation, "First?", store, client=FakeClient([answer, compose]), settings=SETTINGS)
    client = FakeClient([message(text("no tools"))] * 2)
    ask(conversation, "Second?", store, client=client, settings=SETTINGS)
    sent = client.messages.requests[0]["messages"]
    roles = [m["role"] for m in sent]
    assert roles[0] == "user" and sent[0]["content"] == "First?"
    # the second question joined the last (tool_result) user message as a text block
    assert sent[-1]["role"] == "user"
    assert sent[-1]["content"][-1] == {"type": "text", "text": "Second?"}
    assert "assistant" in roles[1:-1]  # the first turn's tool calls are still in the history


def test_asking_never_changes_saved_holdings(concentrated_holdings):
    store = make_store(concentrated_holdings)
    before = [(h.ticker, str(h.shares)) for h in store.list_holdings()]
    conversation = conversation_for(store)
    client = FakeClient(
        [
            message(use("toolu_s", "simulate_reallocation", SIMULATE)),
            message(
                use(
                    "toolu_c",
                    COMPOSE_ANSWER,
                    compose_value("toolu_s", "before.max_drawdown", "max_drawdown"),
                )
            ),
        ]
    )
    ask(conversation, "Sell half?", store, client=client, settings=SETTINGS)
    assert [(h.ticker, str(h.shares)) for h in store.list_holdings()] == before


def test_module_has_no_streamlit_import():
    assert "streamlit" not in vars(chat_data)


# --- citation links: one target per statement per answer --------------------------------------


def rendered(statement_id, metric, value, text="text", from_value=None):
    return RenderedStatement(
        id=statement_id,
        kind="value" if from_value is None else "change",
        metric=metric,
        unit="pct",
        window_kind="valuation",
        tool_call_id="t1",
        context_id="c",
        scenario_id="current",
        value=value,
        text=text,
        from_value=from_value,
    )


def test_the_same_statement_id_gets_a_different_target_in_each_answer():
    assert statement_anchor(1, "S1") != statement_anchor(2, "S1")
    one = statement_markdown(rendered("S1", "weight.A", 0.1), 1)
    two = statement_markdown(rendered("S1", "weight.A", 0.1), 2)
    assert f'<span id="{statement_anchor(1, "S1")}"></span>' in one
    assert f'<span id="{statement_anchor(2, "S1")}"></span>' in two
    first = explanation_markdown("See [S1].", 1)
    second = explanation_markdown("See [S1].", 2)
    assert f"(#{statement_anchor(1, 'S1')})" in first
    assert f"(#{statement_anchor(2, 'S1')})" in second
    assert first != second


def test_statement_text_is_html_escaped_so_only_the_anchor_is_markup():
    line = statement_markdown(rendered("S1", "weight.A", 0.1, text="<b>x</b> & $5"), 1)
    assert "<b>" not in line
    assert "&lt;b&gt;x&lt;/b&gt; &amp; \\$5" in line
    assert line.count("<") == 2  # the anchor's opening tag and its closing tag only


# --- the holdings-change system note ---------------------------------------------------------


def edit_first_holding(store, shares="201"):
    edited = store.list_holdings()[0]
    store.update_holding(Holding(id=edited.id, ticker=edited.ticker, shares=shares))


def compose_script(call_id):
    return [
        message(use(call_id, "simulate_reallocation", SIMULATE)),
        message(
            use(
                "c" + call_id,
                COMPOSE_ANSWER,
                compose_value(call_id, "before.max_drawdown", "max_drawdown"),
            )
        ),
    ]


def test_the_system_note_is_sent_only_after_holdings_change_and_while_old_results_remain(
    concentrated_holdings,
):
    store = make_store(concentrated_holdings)
    conversation = conversation_for(store)
    first = FakeClient(compose_script("toolu_1"))
    ask(conversation, "First?", store, client=first, settings=SETTINGS)
    assert [r["system"] for r in first.messages.requests] == [SYSTEM_PROMPT] * 2

    unchanged = FakeClient(compose_script("toolu_2"))
    ask(conversation, "Second, same holdings?", store, client=unchanged, settings=SETTINGS)
    assert all(r["system"] == SYSTEM_PROMPT for r in unchanged.messages.requests)

    edit_first_holding(store)
    after_edit = FakeClient(compose_script("toolu_3"))
    ask(conversation, "Third, after an edit?", store, client=after_edit, settings=SETTINGS)
    expected = f"{SYSTEM_PROMPT}\n\n{HOLDINGS_CHANGED_NOTE}"
    assert [r["system"] for r in after_edit.messages.requests] == [expected] * 2

    # the earlier results are still in the history, so the note keeps being sent
    later = FakeClient(compose_script("toolu_4"))
    ask(conversation, "Fourth?", store, client=later, settings=SETTINGS)
    assert all(r["system"] == expected for r in later.messages.requests)


def test_the_system_note_contains_no_figures_and_tells_the_model_to_rerun_tools():
    assert "stale" in HOLDINGS_CHANGED_NOTE and "Call the tools again" in HOLDINGS_CHANGED_NOTE
    assert not any(ch.isdigit() for ch in HOLDINGS_CHANGED_NOTE)


# --- disclosures follow the displayed figures, not the explanation ------------------------------


def entry_with(*, verified=True, statements=(), results_table=(), tables=(), explanation="x"):
    turn = AgentTurn(
        outcome=ANSWERED if verified else VERIFICATION_FAILED,
        statements=tuple(statements) if verified else (),
        explanation=explanation if verified else None,
        fallback_message=None if verified else "fallback",
        results_table=tuple(results_table),
    )
    return ChatEntry("q", turn, BASE, tuple(tables), 0, 1)


def test_concentration_note_follows_concentration_statements_even_if_the_text_omits_it():
    entry = entry_with(statements=[rendered("S1", "largest_weight", 0.4)], explanation="Fine.")
    assert disclosures(entry) == (CONCENTRATION_NOTE,)
    for metric in ("weight.EVCO.DEMO", "risk_contribution.EVCO.DEMO", "hhi", "effective_positions"):
        shown = disclosures(entry_with(statements=[rendered("S1", metric, 0.1)]))
        assert CONCENTRATION_NOTE in shown


def test_a_fallback_results_table_carries_the_same_disclosures():
    entry = entry_with(
        verified=False,
        results_table=[rendered("S1", "risk_contribution.BOND.DEMO", -0.002)],
    )
    assert disclosures(entry) == (CONCENTRATION_NOTE, NEGATIVE_RC_NOTE)


def test_a_before_after_table_alone_carries_the_concentration_note_even_in_a_fallback():
    (table,), _ = reallocation_tables([call("t1", simulation())], BASE)
    assert disclosures(entry_with(verified=False, tables=[table])) == (CONCENTRATION_NOTE,)


def test_no_note_when_nothing_about_positions_is_shown():
    entry = entry_with(statements=[rendered("S1", "annualized_volatility", 0.3)])
    assert disclosures(entry) == ()
    assert disclosures(entry_with(verified=False)) == ()


def test_negative_note_only_for_a_negative_risk_contribution_on_either_side():
    positive = entry_with(statements=[rendered("S1", "risk_contribution.A", 0.1)])
    assert NEGATIVE_RC_NOTE not in disclosures(positive)
    from_side = entry_with(
        statements=[rendered("S1", "risk_contribution.A", 0.1, from_value=-0.05)]
    )
    assert NEGATIVE_RC_NOTE in disclosures(from_side)
    weight = entry_with(statements=[rendered("S1", "weight.A", -0.1)])
    assert NEGATIVE_RC_NOTE not in disclosures(weight)
