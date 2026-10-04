import streamlit as st

from components.holdings_editor import render_holdings_editor
from copilot.db.repository import HoldingsRepository
from copilot.db.schema import MIGRATION_REQUIRED_MESSAGE, DatabaseMigrationRequiredError
from copilot.db.session_store import SessionHoldingsStore
from settings_loader import load_settings
from storage import DEFAULT_DB_PATH, sqlite_engine
from validator_wiring import build_ticker_validator


@st.cache_resource
def _local_engine():
    """The engine only; holdings are never cached because that cache is shared across users."""
    return sqlite_engine(DEFAULT_DB_PATH)


def _storage(app_mode: str):
    if app_mode == "demo":
        if "holdings_store" not in st.session_state:
            st.session_state["holdings_store"] = SessionHoldingsStore()
        return st.session_state["holdings_store"]
    return HoldingsRepository(_local_engine())


st.set_page_config(page_title="Portfolio Copilot")
st.title("Portfolio Copilot")

settings = load_settings()
try:
    storage = _storage(settings.app_mode)
except DatabaseMigrationRequiredError:
    # The core detects the old schema without touching the file; nothing is rendered that
    # could write to it.
    st.error(MIGRATION_REQUIRED_MESSAGE)
    st.stop()
validator = build_ticker_validator(settings.app_mode, _local_engine)
render_holdings_editor(storage, settings.app_mode, validator)
