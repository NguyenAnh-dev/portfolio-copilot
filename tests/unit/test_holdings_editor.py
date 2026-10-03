"""Streamlit AppTest checks of the holdings editor, run offline against in-memory stores."""

from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from copilot.config import Settings
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


def editor_script():
    import streamlit as st

    from components.holdings_editor import render_holdings_editor
    from copilot.db.session_store import SessionHoldingsStore
    from copilot.domain import Holding

    if "store" not in st.session_state:
        st.session_state["store"] = SessionHoldingsStore()
    sample = (Holding(ticker="TSLA", shares="100"), Holding(ticker="AAPL", shares="20"))
    render_holdings_editor(st.session_state["store"], sample)


@pytest.fixture
def editor():
    at = AppTest.from_function(editor_script, default_timeout=10)
    at.run()
    assert not at.exception
    return at


def holdings_of(at: AppTest) -> dict[str, Decimal]:
    store = at.session_state["store"]
    return {h.ticker: h.shares for h in store.list_holdings()}


def add(at: AppTest, ticker: str, shares: str) -> AppTest:
    at.text_input(key="add_ticker").set_value(ticker)
    at.text_input(key="add_shares").set_value(shares)
    at.button[0].click()  # the form's submit button
    return at.run()


def test_empty_portfolio_offers_a_sample(editor):
    assert [info.value for info in editor.info] == [
        "No holdings yet. Add one above, or start from a sample."
    ]
    assert [b.label for b in editor.button] == ["Add", "Load sample portfolio"]


def test_add_normalizes_and_clears_the_form(editor):
    add(editor, " tsla ", "10.5")
    assert not editor.exception
    assert holdings_of(editor) == {"TSLA": Decimal("10.5")}
    assert editor.success[0].value == "Added TSLA."
    assert editor.text_input(key="add_ticker").value == ""
    assert editor.text_input(key="add_shares").value == ""


def test_invalid_input_shows_an_error_and_keeps_what_was_typed(editor):
    add(editor, "TSLA", "1.1234567")
    assert holdings_of(editor) == {}
    assert "shares: shares can have at most 6 decimal places" in editor.error[0].value
    assert editor.text_input(key="add_ticker").value == "TSLA"
    assert editor.text_input(key="add_shares").value == "1.1234567"


@pytest.mark.parametrize(
    "ticker, shares, expected",
    [
        ("1ABC", "5", "ticker:"),
        ("TSLA", "0", "shares: shares must be greater than 0"),
        ("TSLA", "-3", "shares: shares must be greater than 0"),
        ("TSLA", "abc", "shares: shares must be a number"),
        ("TSLA", "", "shares: shares must be a number"),
    ],
)
def test_bad_values_are_rejected_with_a_message(editor, ticker, shares, expected):
    add(editor, ticker, shares)
    assert holdings_of(editor) == {}
    assert expected in editor.error[0].value


def test_duplicate_ticker_is_rejected(editor):
    add(editor, "TSLA", "10")
    add(editor, "tsla", "5")
    assert holdings_of(editor) == {"TSLA": Decimal("10")}
    assert "already in the portfolio" in editor.error[0].value


def test_edit_shares_saves_the_new_value(editor):
    add(editor, "TSLA", "10")
    record_id = editor.session_state["store"].list_holdings()[0].id
    editor.text_input(key=f"shares_{record_id}").set_value("12.25")
    editor.button(key=f"save_{record_id}").click()
    editor.run()
    assert holdings_of(editor) == {"TSLA": Decimal("12.25")}
    assert editor.success[0].value == "Updated TSLA to 12.25 shares."


def test_edit_with_invalid_shares_leaves_the_holding_unchanged(editor):
    add(editor, "TSLA", "10")
    record_id = editor.session_state["store"].list_holdings()[0].id
    editor.text_input(key=f"shares_{record_id}").set_value("-1")
    editor.button(key=f"save_{record_id}").click()
    editor.run()
    assert holdings_of(editor) == {"TSLA": Decimal("10")}
    assert "shares must be greater than 0" in editor.error[0].value


def test_delete_removes_the_holding(editor):
    add(editor, "TSLA", "10")
    add(editor, "AAPL", "5")
    record_id = next(
        h.id for h in editor.session_state["store"].list_holdings() if h.ticker == "TSLA"
    )
    editor.button(key=f"delete_{record_id}").click()
    editor.run()
    assert holdings_of(editor) == {"AAPL": Decimal("5")}
    assert editor.success[0].value == "Deleted TSLA."


def test_sample_loads_into_an_empty_portfolio_only(editor):
    editor.button[1].click()
    editor.run()
    assert holdings_of(editor) == {"TSLA": Decimal("100"), "AAPL": Decimal("20")}
    assert editor.success[0].value == "Loaded the sample portfolio."
    assert "Load sample portfolio" not in [b.label for b in editor.button]


def test_sample_does_not_overwrite_holdings_added_after_the_page_rendered(editor):
    # Another tab adds a holding after this page rendered the (then empty) sample button.
    editor.session_state["store"].add_holding(Holding(ticker="MSFT", shares="1"))
    editor.button[1].click()
    editor.run()
    assert holdings_of(editor) == {"MSFT": Decimal("1")}
    assert editor.error[0].value == "The sample can only be loaded into an empty portfolio."


def test_full_app_in_demo_mode_adds_a_holding(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    at = AppTest.from_file(APP_FILE, default_timeout=10).run()
    assert not at.exception
    assert "lost on refresh" in at.caption[0].value
    at.button[1].click().run()  # load the demo sample
    holdings = {h.ticker for h in at.session_state["holdings_store"].list_holdings()}
    assert holdings == {"EVCO.DEMO", "IDX.DEMO"}


def test_demo_sessions_do_not_share_holdings(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    first = AppTest.from_file(APP_FILE, default_timeout=10).run()
    second = AppTest.from_file(APP_FILE, default_timeout=10).run()
    first.button[1].click().run()
    assert first.session_state["holdings_store"].list_holdings() != []
    assert second.session_state["holdings_store"].list_holdings() == []


def test_store_factory_picks_the_store_for_the_mode(tmp_path):
    from store_factory import create_store

    demo = create_store(Settings(app_mode="demo"), tmp_path / "unused.db")
    assert isinstance(demo, SessionHoldingsStore)
    assert not (tmp_path / "unused.db").exists()

    local = create_store(Settings(app_mode="local"), tmp_path / "data" / "portfolio.db")
    assert isinstance(local, HoldingsRepository)
    assert (tmp_path / "data" / "portfolio.db").exists()


def test_full_app_in_local_mode_persists_across_a_restart(monkeypatch, tmp_path):
    import store_factory

    db_path = tmp_path / "data" / "portfolio.db"
    monkeypatch.setattr(store_factory, "DEFAULT_DB_PATH", db_path)
    monkeypatch.setenv("APP_MODE", "local")

    first = AppTest.from_file(APP_FILE, default_timeout=10).run()
    assert "saved to data/portfolio.db" in first.caption[0].value
    first.text_input(key="add_ticker").set_value("tsla")
    first.text_input(key="add_shares").set_value("12.5")
    first.button[0].click().run()
    first.session_state["holdings_store"]._engine.dispose()

    # A brand-new session is a restart: nothing is carried over except the database file.
    restarted = AppTest.from_file(APP_FILE, default_timeout=10).run()
    stored = restarted.session_state["holdings_store"].list_holdings()
    assert [(h.ticker, h.shares) for h in stored] == [("TSLA", Decimal("12.5"))]
    assert any("TSLA" in m.value for m in restarted.markdown)
    restarted.session_state["holdings_store"]._engine.dispose()
