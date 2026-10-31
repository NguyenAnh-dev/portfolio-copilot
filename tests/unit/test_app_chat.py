"""The Chat tab, run headless with a scripted fake model (synthetic prices, no network)."""

from pathlib import Path

import pytest
from clock_support import FrozenDatetime
from streamlit.testing.v1 import AppTest
from test_agent_loop import FakeClient, message, text, use
from test_chat_data import SIMULATE, compose_value

import chat_data
import components.chat
from chat_data import COMPARE_COLUMNS, STALE_NOTICE
from copilot.agent.loop import COMPOSE_ANSWER, VERIFICATION_FALLBACK
from copilot.config import MissingApiKeyError
from copilot.domain import Holding
from risk_data import CONCENTRATION_NOTE

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")
CHAT_TAB = 5
SENTINEL_KEY = "sentinel-key-do-not-show"

pytestmark = pytest.mark.usefixtures("frozen_now")


def _answer_script(call_id="toolu_s"):
    return [
        message(use(call_id, "simulate_reallocation", SIMULATE)),
        message(
            use(
                "toolu_c" + call_id,
                COMPOSE_ANSWER,
                compose_value(call_id, "before.max_drawdown", "max_drawdown"),
            )
        ),
    ]


@pytest.fixture
def chat_app(monkeypatch, concentrated_holdings):
    """The demo app with the concentrated holdings saved and a scripted model."""
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL_KEY)
    monkeypatch.setattr(chat_data, "datetime", FrozenDatetime)
    app = AppTest.from_file(APP_FILE, default_timeout=60)
    app.run()
    for holding in concentrated_holdings:
        app.session_state["holdings_store"].add_holding(holding)
    return app


def _use_client(monkeypatch, script):
    client = FakeClient(script)
    monkeypatch.setattr(components.chat, "make_client", lambda settings: client)
    return client


def _ask(app, question):
    app.chat_input[0].set_value(question).run()
    assert not app.exception
    return app


def _chat_text(app):
    tab = app.tabs[CHAT_TAB]
    return [m.value for m in tab.markdown]


def test_without_an_api_key_the_tab_explains_and_offers_no_input(chat_app, monkeypatch):
    def refuse(settings):
        raise MissingApiKeyError("ANTHROPIC_API_KEY is not set.")

    monkeypatch.setattr(components.chat, "make_client", refuse)
    chat_app.run()
    assert not chat_app.exception
    assert any("ANTHROPIC_API_KEY is not set" in i.value for i in chat_app.tabs[CHAT_TAB].info)
    assert len(chat_app.chat_input) == 0


def test_without_holdings_the_tab_asks_for_holdings(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setattr(components.chat, "make_client", lambda settings: FakeClient([]))
    app = AppTest.from_file(APP_FILE, default_timeout=30).run()
    assert any("Add holdings" in i.value for i in app.tabs[CHAT_TAB].info)
    assert len(app.chat_input) == 0


def test_a_what_if_question_renders_statements_then_explanation_then_the_table(
    chat_app, monkeypatch
):
    client = _use_client(monkeypatch, _answer_script())
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")

    texts = _chat_text(chat_app)
    heading_statements = texts.index("**Verified statements**")
    statement_index = next(
        i for i, t in enumerate(texts) if t.startswith('<span id="chat-1-s1"></span>**S1** · ')
    )
    heading_explanation = next(i for i, t in enumerate(texts) if t.startswith("**Explanation"))
    explanation_index = texts.index("Mainly **[S1](#chat-1-s1)**.")
    assert heading_statements < statement_index < heading_explanation < explanation_index

    tab = chat_app.tabs[CHAT_TAB]
    assert [s.value for s in tab.subheader] == [
        "Before and after: Hypothetical reallocation (saved holdings unchanged) (realloc:1)"
    ]
    (frame,) = [d.value for d in tab.dataframe]
    assert list(frame.columns) == COMPARE_COLUMNS
    assert len(frame) == 7
    assert any(e.label == "Show tool results" for e in tab.expander)
    assert len(client.messages.requests) == 2


def test_the_table_appears_with_the_fallback_when_verification_fails(chat_app, monkeypatch):
    plain = message(text("It would lower risk by 12%."))
    _use_client(
        monkeypatch, [message(use("toolu_s", "simulate_reallocation", SIMULATE)), plain, plain]
    )
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")
    tab = chat_app.tabs[CHAT_TAB]
    assert any(VERIFICATION_FALLBACK in i.value for i in tab.info)
    assert "**Explanation (AI-written, not verified figures)**" not in _chat_text(chat_app)
    assert len(tab.dataframe) == 1  # the before/after table, from the tool result alone


def test_editing_holdings_shows_the_notice_and_the_next_answer_reruns_tools(chat_app, monkeypatch):
    client = _use_client(monkeypatch, [*_answer_script("toolu_s"), *_answer_script("toolu_s2")])
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")
    assert not any(STALE_NOTICE in w.value for w in chat_app.tabs[CHAT_TAB].warning)

    store = chat_app.session_state["holdings_store"]
    first = store.list_holdings()[0]
    store.update_holding(Holding(id=first.id, ticker=first.ticker, shares="201"))
    chat_app.run()
    tab = chat_app.tabs[CHAT_TAB]
    assert any(STALE_NOTICE in w.value for w in tab.warning)
    assert any(w.value.startswith("Stale: ") for w in tab.warning)
    # the stale answer's figures sit in a collapsed expander, not in the open page
    assert any(e.label == "Show the stale answer" for e in tab.expander)

    requests_before = len(client.messages.requests)
    _ask(chat_app, "And after the edit?")
    assert len(client.messages.requests) == requests_before + 2
    # the second answer ran the tool again, as a new scenario on the edited holdings
    assert any("realloc:2" in s.value for s in chat_app.tabs[CHAT_TAB].subheader)
    saved = chat_app.session_state["holdings_store"].list_holdings()[0]
    assert str(saved.shares) == "201"


def test_the_api_key_is_never_shown(chat_app, monkeypatch):
    _use_client(monkeypatch, _answer_script())
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")
    tab = chat_app.tabs[CHAT_TAB]
    shown = [m.value for m in tab.markdown] + [c.value for c in tab.caption]
    shown += [w.value for w in tab.warning] + [i.value for i in tab.info]
    assert not any(SENTINEL_KEY in value for value in shown)


def test_two_answers_use_separate_citation_targets(chat_app, monkeypatch):
    _use_client(monkeypatch, [*_answer_script("toolu_s"), *_answer_script("toolu_s2")])
    chat_app.run()
    _ask(chat_app, "First?")
    _ask(chat_app, "Second?")
    texts = _chat_text(chat_app)
    for number in (1, 2):
        assert f"Mainly **[S1](#chat-{number}-s1)**." in texts
        assert sum(t.startswith(f'<span id="chat-{number}-s1"></span>') for t in texts) == 1


def test_the_concentration_note_shows_with_a_fallback_table_and_without_citations(
    chat_app, monkeypatch
):
    plain = message(text("It would lower risk."))
    _use_client(
        monkeypatch, [message(use("toolu_s", "simulate_reallocation", SIMULATE)), plain, plain]
    )
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")
    captions = [c.value for c in chat_app.tabs[CHAT_TAB].caption]
    assert captions.count(CONCENTRATION_NOTE) == 1


def test_the_concentration_note_shows_on_a_verified_answer_citing_no_concentration_figure(
    chat_app, monkeypatch
):
    _use_client(monkeypatch, _answer_script())
    chat_app.run()
    _ask(chat_app, "What if I sell half of EVCO?")
    captions = [c.value for c in chat_app.tabs[CHAT_TAB].caption]
    assert captions.count(CONCENTRATION_NOTE) == 1  # from the before/after table
