from pathlib import Path

import pytest
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from streamlit.testing.v1 import AppTest

from copilot.db.protocol import DuplicateTickerError
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from copilot.domain import Holding
from sample_portfolios import DEMO_SAMPLE, LOCAL_SAMPLE, replace_with_sample, sample_for_mode
from storage import DEFAULT_DB_PATH, PROJECT_ROOT, sqlite_engine

APP_FILE = str(Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py")


def _pairs(storage):
    return [(h.ticker, str(h.shares)) for h in storage.list_holdings()]


# --- sample portfolios -------------------------------------------------------------------------


def test_demo_sample_is_fictional_and_local_sample_has_no_demo_tickers():
    assert all(t.endswith(".DEMO") for t, _ in DEMO_SAMPLE.positions)
    assert not any(".DEMO" in t for t, _ in LOCAL_SAMPLE.positions)


def test_sample_for_mode():
    assert sample_for_mode("demo") is DEMO_SAMPLE
    assert sample_for_mode("local") is LOCAL_SAMPLE


@pytest.mark.parametrize("mode", ["demo", "local"])
def test_every_sample_position_is_a_valid_holding(mode):
    for ticker, shares in sample_for_mode(mode).positions:
        Holding(ticker=ticker, shares=shares)


def test_replace_with_sample_replaces_existing_holdings():
    store = SessionHoldingsStore()
    store.add_holding(Holding(ticker="ZZZ", shares="3"))
    replace_with_sample(store, "demo")
    assert sorted(_pairs(store)) == sorted(DEMO_SAMPLE.positions)


def test_replace_with_sample_works_on_empty_storage():
    store = SessionHoldingsStore()
    replace_with_sample(store, "local")
    assert sorted(_pairs(store)) == sorted(LOCAL_SAMPLE.positions)


# --- local database location -------------------------------------------------------------------


def test_default_db_path_is_under_project_root_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert DEFAULT_DB_PATH == PROJECT_ROOT / "data" / "portfolio.db"


def test_sqlite_engine_creates_folder_and_holdings_survive_a_restart(tmp_path):
    db_path = tmp_path / "nested" / "portfolio.db"
    first = HoldingsRepository(sqlite_engine(db_path))
    first.add_holding(Holding(ticker="aapl", shares="1.25"))

    restarted = HoldingsRepository(sqlite_engine(db_path))
    assert _pairs(restarted) == [("AAPL", "1.25")]


# --- the page, run headless in demo mode -------------------------------------------------------


@pytest.fixture
def demo_app(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.run()
    assert not app.exception
    return app


def _store(app) -> SessionHoldingsStore:
    return app.session_state["holdings_store"]


def _text_input(app, label):
    return next(t for t in app.text_input if t.label == label)


def _button(app, label):
    return next(b for b in app.button if b.label == label)


def test_page_starts_empty_in_demo_mode(demo_app):
    assert _store(demo_app).list_holdings() == []
    assert any("No holdings yet" in i.value for i in demo_app.info)


def test_demo_sessions_do_not_share_holdings(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    first = AppTest.from_file(APP_FILE, default_timeout=30).run()
    second = AppTest.from_file(APP_FILE, default_timeout=30).run()
    _text_input(first, "Ticker").set_value("TSLA")
    _text_input(first, "Shares").set_value("2")
    first.button[0].click().run()
    assert _pairs(_store(first)) == [("TSLA", "2")]
    assert _store(second).list_holdings() == []
    assert _store(first) is not _store(second)


def test_add_holding(demo_app):
    _text_input(demo_app, "Ticker").set_value(" tsla ")
    _text_input(demo_app, "Shares").set_value("2.5")
    demo_app.button[0].click().run()
    assert _pairs(_store(demo_app)) == [("TSLA", "2.5")]
    assert not demo_app.exception


def test_add_rejects_invalid_input_with_a_message(demo_app):
    _text_input(demo_app, "Ticker").set_value("TSLA")
    _text_input(demo_app, "Shares").set_value("-1")
    demo_app.button[0].click().run()
    assert _store(demo_app).list_holdings() == []
    assert any("greater than 0" in e.value for e in demo_app.error)


def test_add_rejects_duplicate_ticker(demo_app):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    _text_input(demo_app, "Ticker").set_value("tsla")
    _text_input(demo_app, "Shares").set_value("2")
    demo_app.button[0].click().run()
    assert _pairs(_store(demo_app)) == [("TSLA", "1")]
    assert any("already in the portfolio" in e.value for e in demo_app.error)


def test_edit_holding(demo_app):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    edit_shares = [t for t in demo_app.text_input if t.label == "Shares"][1]
    edit_shares.set_value("7")
    demo_app.button[1].click().run()
    assert _pairs(_store(demo_app)) == [("TSLA", "7")]


def test_delete_holding(demo_app):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    _button(demo_app, "Delete TSLA").click().run()
    assert _store(demo_app).list_holdings() == []


def test_load_sample_into_empty_portfolio(demo_app):
    _button(demo_app, "Load sample portfolio").click().run()
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)


def test_load_sample_requires_explicit_replace_confirmation(demo_app):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    assert _button(demo_app, "Load sample portfolio").disabled
    demo_app.checkbox[0].check().run()
    _button(demo_app, "Load sample portfolio").click().run()
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)


# --- stale pages: holdings changed after the page the user is looking at was rendered -----------


def _stale_warning(app):
    return any("changed since" in w.value for w in app.warning)


def test_stale_empty_page_does_not_overwrite_holdings_added_since_render(demo_app):
    # The page was rendered empty, so it offered the sample with no confirmation.
    assert not demo_app.checkbox
    _store(demo_app).add_holding(Holding(ticker="ZZZ", shares="3"))  # e.g. another tab

    _button(demo_app, "Load sample portfolio").click().run()

    assert _pairs(_store(demo_app)) == [("ZZZ", "3")]
    assert _stale_warning(demo_app)
    assert not demo_app.exception
    # The re-rendered page now asks for the explicit confirmation, and honors it.
    assert _button(demo_app, "Load sample portfolio").disabled
    demo_app.checkbox[0].check().run()
    _button(demo_app, "Load sample portfolio").click().run()
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)
    assert not _stale_warning(demo_app)


def test_confirmation_given_before_holdings_changed_is_not_reused(demo_app):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    demo_app.checkbox[0].check().run()
    assert not _button(demo_app, "Load sample portfolio").disabled
    _store(demo_app).add_holding(Holding(ticker="ZZZ", shares="3"))  # changed after the tick

    _button(demo_app, "Load sample portfolio").click().run()

    assert _pairs(_store(demo_app)) == [("TSLA", "1"), ("ZZZ", "3")]
    assert _stale_warning(demo_app)
    assert demo_app.checkbox[0].value is False
    assert _button(demo_app, "Load sample portfolio").disabled
    demo_app.checkbox[0].check().run()
    _button(demo_app, "Load sample portfolio").click().run()
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)


def test_an_edit_since_render_also_counts_as_a_change(demo_app):
    saved = _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    demo_app.checkbox[0].check().run()
    _store(demo_app).update_holding(Holding(id=saved.id, ticker="TSLA", shares="9"))

    _button(demo_app, "Load sample portfolio").click().run()

    assert _pairs(_store(demo_app)) == [("TSLA", "9")]
    assert _stale_warning(demo_app)


def test_no_stale_warning_when_nothing_changed_since_render(demo_app):
    _button(demo_app, "Load sample portfolio").click().run()
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)
    assert not _stale_warning(demo_app)


def test_own_add_edit_and_delete_do_not_trigger_the_stale_warning(demo_app):
    _text_input(demo_app, "Ticker").set_value("TSLA")
    _text_input(demo_app, "Shares").set_value("2")
    demo_app.button[0].click().run()
    assert _pairs(_store(demo_app)) == [("TSLA", "2")]
    assert not _stale_warning(demo_app)

    [t for t in demo_app.text_input if t.label == "Shares"][1].set_value("3")
    demo_app.button[1].click().run()
    assert _pairs(_store(demo_app)) == [("TSLA", "3")]
    assert not _stale_warning(demo_app)

    _button(demo_app, "Delete TSLA").click().run()
    assert _store(demo_app).list_holdings() == []
    assert not _stale_warning(demo_app)


def test_stale_click_is_ignored_even_when_the_button_is_enabled(demo_app):
    # The page showed one holding; another tab then deleted it, so the portfolio is empty
    # and the button is enabled. The click was made against the outdated page.
    saved = _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    demo_app.run()
    demo_app.checkbox[0].check().run()
    assert not _button(demo_app, "Load sample portfolio").disabled
    _store(demo_app).delete_holding(saved.id)

    _button(demo_app, "Load sample portfolio").click().run()

    assert _store(demo_app).list_holdings() == []
    assert _stale_warning(demo_app)
    _button(demo_app, "Load sample portfolio").click().run()  # page is current now
    assert sorted(_pairs(_store(demo_app))) == sorted(DEMO_SAMPLE.positions)


def test_local_stale_page_does_not_overwrite_holdings_added_since_render(monkeypatch, local_db):
    app = _local_app(monkeypatch, local_db)
    HoldingsRepository(sqlite_engine(local_db)).add_holding(Holding(ticker="ZZZ", shares="1"))

    _button(app, "Load sample portfolio").click().run()

    assert _saved(local_db) == [("ZZZ", "1")]
    assert _stale_warning(app)
    app.checkbox[0].check().run()
    _button(app, "Load sample portfolio").click().run()
    assert sorted(_saved(local_db)) == sorted(LOCAL_SAMPLE.positions)


# --- sample replacement failures ----------------------------------------------------------------


def _snapshot(storage):
    return [h.model_dump() for h in storage.list_holdings()]


def test_replace_with_sample_failure_keeps_the_original_portfolio(monkeypatch):
    store = SessionHoldingsStore()
    store.add_holding(Holding(ticker="ZZZ", shares="3"))
    before = _snapshot(store)

    def boom(self, new_holdings):
        raise DuplicateTickerError("boom")

    monkeypatch.setattr(SessionHoldingsStore, "replace_holdings", boom)
    with pytest.raises(DuplicateTickerError):
        replace_with_sample(store, "demo")
    assert _snapshot(store) == before


@pytest.mark.parametrize("error", [DuplicateTickerError("repeat"), SQLAlchemyError("db locked")])
def test_page_shows_an_error_and_keeps_holdings_when_sample_loading_fails(
    demo_app, monkeypatch, error
):
    _store(demo_app).add_holding(Holding(ticker="TSLA", shares="1"))
    before = _snapshot(_store(demo_app))
    demo_app.run()

    def boom(self, new_holdings):
        raise error

    monkeypatch.setattr(SessionHoldingsStore, "replace_holdings", boom)
    demo_app.checkbox[0].check().run()
    _button(demo_app, "Load sample portfolio").click().run()

    assert not demo_app.exception
    assert any("your holdings are unchanged" in e.value for e in demo_app.error)
    assert _snapshot(_store(demo_app)) == before


# --- the page, run headless in local mode on a temp database -----------------------------------


def _local_app(monkeypatch, db_path):
    monkeypatch.setenv("APP_MODE", "local")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", db_path)
    st.cache_resource.clear()  # the engine cache is shared across runs in this process
    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.run()
    assert not app.exception
    return app


@pytest.fixture
def local_db(monkeypatch, tmp_path):
    db_path = tmp_path / "data" / "portfolio.db"
    yield db_path
    st.cache_resource.clear()


def _saved(db_path):
    return _pairs(HoldingsRepository(sqlite_engine(db_path)))


def _make_old_database(db_path):
    """A synthetic database from before AUTOINCREMENT, holding one real-looking row."""
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    try:
        con.execute(
            "CREATE TABLE portfolios (id INTEGER NOT NULL, name VARCHAR NOT NULL, "
            "benchmark_ticker VARCHAR NOT NULL, created_at VARCHAR NOT NULL, PRIMARY KEY (id))"
        )
        con.execute(
            "INSERT INTO portfolios VALUES (1, 'My portfolio', 'SPY', '2026-01-01T00:00:00+00:00')"
        )
        con.execute(
            "CREATE TABLE holdings (id INTEGER NOT NULL PRIMARY KEY, "
            "portfolio_id INTEGER NOT NULL, "
            "ticker VARCHAR NOT NULL, shares TEXT NOT NULL, created_at VARCHAR NOT NULL, "
            "updated_at VARCHAR NOT NULL, "
            "CONSTRAINT uq_holdings_portfolio_ticker UNIQUE (portfolio_id, ticker), "
            "FOREIGN KEY(portfolio_id) REFERENCES portfolios (id))"
        )
        con.execute(
            "INSERT INTO holdings VALUES (4, 1, 'AAPL', '1.500000', "
            "'2026-01-02T03:04:05.123456+00:00', '2026-01-02T03:04:05.123456+00:00')"
        )
        con.commit()
    finally:
        con.close()


def test_local_page_tells_the_user_an_old_database_needs_migration(monkeypatch, local_db):
    _make_old_database(local_db)
    before = local_db.read_bytes()
    monkeypatch.setenv("APP_MODE", "local")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", local_db)
    st.cache_resource.clear()

    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.run()

    assert not app.exception
    assert [e.value for e in app.error] == [
        "This database requires migration. Your saved holdings have not been changed."
    ]
    # Nothing that could write is offered, and nothing was written.
    assert not app.text_input and not app.button and not app.checkbox
    assert local_db.read_bytes() == before


def test_the_migration_message_survives_reruns_and_still_never_writes(monkeypatch, local_db):
    _make_old_database(local_db)
    before = local_db.read_bytes()
    monkeypatch.setenv("APP_MODE", "local")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", local_db)
    st.cache_resource.clear()

    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.run()
    app.run()

    assert len(app.error) == 1
    assert local_db.read_bytes() == before


def test_demo_mode_is_unaffected_by_an_old_local_database(monkeypatch, local_db):
    _make_old_database(local_db)
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setattr("storage.DEFAULT_DB_PATH", local_db)

    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.run()

    assert not app.exception
    assert not app.error
    assert any(t.label == "Ticker" for t in app.text_input)


def test_local_page_add_edit_delete_persist_to_the_database_file(monkeypatch, local_db):
    app = _local_app(monkeypatch, local_db)
    _text_input(app, "Ticker").set_value("aapl")
    _text_input(app, "Shares").set_value("3")
    app.button[0].click().run()
    assert _saved(local_db) == [("AAPL", "3")]

    [t for t in app.text_input if t.label == "Shares"][1].set_value("4.5")
    app.button[1].click().run()
    assert _saved(local_db) == [("AAPL", "4.5")]

    _button(app, "Delete AAPL").click().run()
    assert _saved(local_db) == []
    assert not app.exception


def test_local_page_holdings_survive_a_restart(monkeypatch, local_db):
    app = _local_app(monkeypatch, local_db)
    _text_input(app, "Ticker").set_value("MSFT")
    _text_input(app, "Shares").set_value("2")
    app.button[0].click().run()

    restarted = _local_app(monkeypatch, local_db)
    shown = [row for df in restarted.dataframe for row in df.value.to_dict("records")]
    assert {"Ticker": "MSFT", "Shares": "2"} in shown
    assert _saved(local_db) == [("MSFT", "2")]


def test_local_page_loads_the_local_sample_with_confirmation(monkeypatch, local_db):
    app = _local_app(monkeypatch, local_db)
    _store_holding = HoldingsRepository(sqlite_engine(local_db))
    _store_holding.add_holding(Holding(ticker="ZZZ", shares="1"))
    app.run()
    assert _button(app, "Load sample portfolio").disabled
    app.checkbox[0].check().run()
    _button(app, "Load sample portfolio").click().run()
    assert sorted(_saved(local_db)) == sorted(LOCAL_SAMPLE.positions)


def test_local_page_keeps_saved_holdings_when_sample_loading_fails(monkeypatch, local_db):
    app = _local_app(monkeypatch, local_db)
    HoldingsRepository(sqlite_engine(local_db)).add_holding(Holding(ticker="ZZZ", shares="1"))
    app.run()

    def boom(self, new_holdings):
        raise SQLAlchemyError("db locked")

    monkeypatch.setattr(HoldingsRepository, "replace_holdings", boom)
    app.checkbox[0].check().run()
    _button(app, "Load sample portfolio").click().run()

    assert any("your holdings are unchanged" in e.value for e in app.error)
    assert _saved(local_db) == [("ZZZ", "1")]
