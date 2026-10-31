"""Chat tab: verified statements first, then the AI's explanation, then app-built tables.

Every figure on this tab is app-rendered: statements come from `render_statements`, the
before/after tables from the tool results (see `chat_data`), and the "Show tool results" expander
is the raw envelope. The explanation is the model's text, shown apart from them. Chat never
writes holdings: the tools get a read-only getter.
"""

import pandas as pd
import streamlit as st

from chat_data import (
    COMPARE_COLUMNS,
    STALE_NOTICE,
    STALE_TABLES_NOTE,
    ChatEntry,
    Conversation,
    ReallocationTable,
    ask,
    disclosures,
    explanation_markdown,
    is_stale,
    markdown_safe,
    new_conversation,
    statement_markdown,
    tool_summary,
)
from copilot.agent.client import make_client
from copilot.agent.render import RenderedStatement
from copilot.config import MissingApiKeyError, Settings
from copilot.db.protocol import HoldingsStorage
from copilot.engine.context import base_portfolio_hash
from copilot.market_data.service import MarketDataService
from copilot.validation import TickerValidator
from whatif_data import DELTA_NOTE, HYPOTHETICAL_NOTE

_CONVERSATION_KEY = "chat_conversation"
_STATEMENT_NOTE = (
    "Verified statements: every figure is rendered by the app from tool results. "
    "The explanation below them is written by the AI and is not a verified figure."
)


def _statements(statements: tuple[RenderedStatement, ...], number: int) -> None:
    for s in statements:
        st.markdown(statement_markdown(s, number), unsafe_allow_html=True)


def _table(table: ReallocationTable) -> None:
    st.subheader(f"Before and after: {table.title}")
    st.caption(HYPOTHETICAL_NOTE)
    for line in table.trade_lines:
        st.write(markdown_safe(line))
    st.dataframe(
        pd.DataFrame(
            [[r.metric, r.before, r.after, r.change, r.basis] for r in table.rows],
            columns=COMPARE_COLUMNS,
        ),
        hide_index=True,
        width="stretch",
    )
    st.caption(DELTA_NOTE)
    for warning in table.warnings:
        st.warning(warning)
    for problem in table.problems:
        st.warning(f"Not shown: {problem}")
    for note in table.notes:
        st.caption(note)


def _entry_body(entry: ChatEntry) -> None:
    turn = entry.turn
    if turn.verified:
        st.caption(_STATEMENT_NOTE)
        st.markdown("**Verified statements**")
        _statements(turn.statements, entry.number)
        st.markdown("**Explanation (AI-written, not verified figures)**")
        st.markdown(explanation_markdown(turn.explanation or "", entry.number))
    else:
        st.info(turn.fallback_message)
        if turn.results_table:
            st.markdown("**Verified results**")
            _statements(turn.results_table, entry.number)
    if entry.stale_tables:
        st.info(STALE_TABLES_NOTE.format(n=entry.stale_tables))
    for table in entry.tables:
        _table(table)
    for note in disclosures(entry):
        st.caption(note)
    if turn.tool_calls:
        with st.expander("Show tool results"):
            for call in turn.tool_calls:
                st.json(tool_summary(call), expanded=False)


def _render_entry(entry: ChatEntry, current_hash: str) -> None:
    with st.chat_message("user"):
        st.write(entry.question)
    with st.chat_message("assistant"):
        if is_stale(entry, current_hash):
            st.warning("Stale: computed before your holdings changed.")
            with st.expander("Show the stale answer"):
                _entry_body(entry)
        else:
            _entry_body(entry)


def _conversation(
    storage: HoldingsStorage,
    app_mode: str,
    service: MarketDataService,
    validator: TickerValidator,
) -> Conversation:
    if _CONVERSATION_KEY not in st.session_state:
        st.session_state[_CONVERSATION_KEY] = new_conversation(
            storage, app_mode, service, validator
        )
    return st.session_state[_CONVERSATION_KEY]


def render_chat(
    storage: HoldingsStorage,
    app_mode: str,
    service: MarketDataService,
    validator: TickerValidator,
    settings: Settings,
) -> None:
    holdings = storage.list_holdings()
    if not holdings:
        st.info("Add holdings in the Holdings tab to ask about your portfolio.")
        return
    try:
        client = make_client(settings)
    except MissingApiKeyError as exc:
        st.info(str(exc))
        return

    conversation = _conversation(storage, app_mode, service, validator)
    current_hash = base_portfolio_hash(holdings)
    if any(is_stale(e, current_hash) for e in conversation.entries):
        st.warning(STALE_NOTICE)
    st.caption("Answers use hypothetical historical figures and are not investment advice.")

    for entry in conversation.entries:
        _render_entry(entry, current_hash)

    question = st.chat_input("Ask about your portfolio")
    if not question:
        return
    with st.spinner("Analyzing your portfolio…"):
        entry = ask(conversation, question, storage, client=client, settings=settings)
    _render_entry(entry, base_portfolio_hash(storage.list_holdings()))
