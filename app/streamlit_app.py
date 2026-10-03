import streamlit as st

from components.holdings_editor import render_holdings_editor
from copilot.sample_portfolio import sample_holdings
from settings_loader import load_settings
from store_factory import create_store

st.set_page_config(page_title="Portfolio Copilot")
st.title("Portfolio Copilot")

settings = load_settings()
if "holdings_store" not in st.session_state:
    st.session_state["holdings_store"] = create_store(settings)

if settings.app_mode == "demo":
    st.caption("Demo mode: holdings live in this browser session only and are lost on refresh.")
else:
    st.caption("Local mode: holdings are saved to data/portfolio.db on this machine.")

render_holdings_editor(st.session_state["holdings_store"], sample_holdings(settings.app_mode))
