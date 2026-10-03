"""Holdings editor: table, add, edit, delete, and load-sample controls. UI only."""

import streamlit as st
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError, HoldingsStorage
from copilot.domain import Holding
from sample_portfolios import replace_with_sample, sample_for_mode

_FLASH_KEY = "holdings_flash"


def _flash(kind: str, message: str) -> None:
    """Keep a message across the rerun that follows every change."""
    st.session_state[_FLASH_KEY] = (kind, message)
    st.rerun()


def _show_flash() -> None:
    kind, message = st.session_state.pop(_FLASH_KEY, (None, None))
    if kind == "success":
        st.success(message)
    elif kind == "error":
        st.error(message)


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())


def _add_form(storage: HoldingsStorage) -> None:
    with st.form("add_holding", clear_on_submit=True):
        st.markdown("**Add a holding**")
        ticker = st.text_input("Ticker")
        shares = st.text_input("Shares", help="Up to 6 decimal places.")
        if st.form_submit_button("Add holding"):
            try:
                saved = storage.add_holding(Holding(ticker=ticker, shares=shares))
            except ValidationError as exc:
                st.error(_validation_message(exc))
            except DuplicateTickerError as exc:
                st.error(str(exc))
            else:
                _flash("success", f"Added {saved.ticker}.")


def _edit_delete(storage: HoldingsStorage, holdings: list[Holding]) -> None:
    st.markdown("**Edit or delete a holding**")
    chosen = st.selectbox("Holding", holdings, format_func=lambda h: h.ticker)
    with st.form(f"edit_holding_{chosen.id}"):
        ticker = st.text_input("Ticker", value=chosen.ticker)
        shares = st.text_input("Shares", value=str(chosen.shares))
        if st.form_submit_button("Save changes"):
            try:
                saved = storage.update_holding(Holding(id=chosen.id, ticker=ticker, shares=shares))
            except ValidationError as exc:
                st.error(_validation_message(exc))
            except (DuplicateTickerError, HoldingNotFoundError) as exc:
                st.error(str(exc))
            else:
                _flash("success", f"Updated {saved.ticker}.")
    if st.button(f"Delete {chosen.ticker}"):
        try:
            storage.delete_holding(chosen.id)
        except HoldingNotFoundError as exc:
            st.error(str(exc))
        else:
            _flash("success", f"Deleted {chosen.ticker}.")


def _sample_section(storage: HoldingsStorage, app_mode: str, has_holdings: bool) -> None:
    sample = sample_for_mode(app_mode)
    st.markdown("**Sample portfolio**")
    st.caption(sample.label)
    st.dataframe(
        [{"Ticker": t, "Shares": s} for t, s in sample.positions],
        hide_index=True,
    )
    confirmed = True
    if has_holdings:
        confirmed = st.checkbox("Replace my current holdings with the sample")
    if st.button("Load sample portfolio", disabled=not confirmed):
        try:
            replace_with_sample(storage, app_mode)
        except (ValueError, SQLAlchemyError) as exc:
            st.error(f"Could not load the sample; your holdings are unchanged. ({exc})")
        else:
            _flash("success", "Sample portfolio loaded.")


def render_holdings_editor(storage: HoldingsStorage, app_mode: str) -> None:
    st.header("Holdings")
    if app_mode == "demo":
        st.caption("Demo mode: holdings are kept only for this browser session.")
    else:
        st.caption("Holdings are saved to a local database and survive restarts.")
    _show_flash()

    holdings = storage.list_holdings()
    if holdings:
        st.dataframe(
            [{"Ticker": h.ticker, "Shares": str(h.shares)} for h in holdings],
            hide_index=True,
        )
    else:
        st.info("No holdings yet. Add one below or load the sample portfolio.")

    _add_form(storage)
    if holdings:
        _edit_delete(storage, holdings)
    _sample_section(storage, app_mode, bool(holdings))
