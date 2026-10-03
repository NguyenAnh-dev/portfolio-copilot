import streamlit as st

from components.holdings_editor import render_holdings_editor
<<<<<<< HEAD
from copilot.sample_portfolio import sample_holdings
from settings_loader import load_settings
from store_factory import create_store
=======
from copilot.db.repository import HoldingsRepository
from copilot.db.session_store import SessionHoldingsStore
from settings_loader import load_settings
from storage import DEFAULT_DB_PATH, sqlite_engine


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

>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484

st.set_page_config(page_title="Portfolio Copilot")
st.title("Portfolio Copilot")

settings = load_settings()
<<<<<<< HEAD
if "holdings_store" not in st.session_state:
    st.session_state["holdings_store"] = create_store(settings)

if settings.app_mode == "demo":
    st.caption("Demo mode: holdings live in this browser session only and are lost on refresh.")
else:
    st.caption("Local mode: holdings are saved to data/portfolio.db on this machine.")

render_holdings_editor(st.session_state["holdings_store"], sample_holdings(settings.app_mode))
=======
render_holdings_editor(_storage(settings.app_mode), settings.app_mode)
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
