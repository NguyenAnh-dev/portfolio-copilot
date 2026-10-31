import streamlit as st

from components.chat import render_chat
from components.coverage import render_coverage
from components.holdings_editor import render_holdings_editor
from components.overview import render_overview
from components.risk import render_risk
from components.whatif import render_whatif
from copilot.db.repository import HoldingsRepository
from copilot.db.schema import MIGRATION_REQUIRED_MESSAGE, DatabaseMigrationRequiredError
from copilot.db.session_store import SessionHoldingsStore
from overview_data import build_market_service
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


def _market_service(app_mode: str):
    """Prices only, never holdings. Demo mode keeps its in-memory cache in the session."""
    if app_mode == "demo":
        if "market_service" not in st.session_state:
            st.session_state["market_service"] = build_market_service(app_mode, _local_engine)
        return st.session_state["market_service"]
    return build_market_service(app_mode, _local_engine)


overview_tab, risk_tab, coverage_tab, holdings_tab, whatif_tab, chat_tab = st.tabs(
    ["Overview", "Risk", "Coverage", "Holdings", "What-if", "Chat"]
)
with holdings_tab:
    render_holdings_editor(storage, settings.app_mode, validator)
with overview_tab:
    render_overview(storage, settings.app_mode, _market_service(settings.app_mode))
with risk_tab:
    render_risk(storage, settings.app_mode, _market_service(settings.app_mode))
with coverage_tab:
    render_coverage(storage, settings.app_mode, _market_service(settings.app_mode))
with whatif_tab:
    render_whatif(storage, settings.app_mode, _market_service(settings.app_mode), validator)
with chat_tab:
    render_chat(storage, settings.app_mode, _market_service(settings.app_mode), validator, settings)
