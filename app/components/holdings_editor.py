<<<<<<< HEAD
"""Holdings editor: add, edit shares, delete, and load a sample portfolio. UI only."""

from collections.abc import Sequence

import streamlit as st
from pydantic import ValidationError

from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError, HoldingsStore
from copilot.domain import Holding, HoldingRecord

FLASH_KEY = "holdings_flash"
ADD_TICKER_KEY = "add_ticker"
ADD_SHARES_KEY = "add_shares"


def _flash(kind: str, message: str) -> None:
    st.session_state[FLASH_KEY] = (kind, message)


def _describe(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{item['loc'][0]}: {item['msg'].removeprefix('Value error, ')}"
            for item in error.errors()
        )
    return str(error)


def _add(store: HoldingsStore) -> None:
    try:
        holding = Holding(
            ticker=st.session_state[ADD_TICKER_KEY], shares=st.session_state[ADD_SHARES_KEY]
        )
        record = store.add_holding(holding)
    except (ValidationError, DuplicateTickerError) as error:
        _flash("error", _describe(error))
        return
    st.session_state[ADD_TICKER_KEY] = ""
    st.session_state[ADD_SHARES_KEY] = ""
    _flash("success", f"Added {record.ticker}.")


def _save(store: HoldingsStore, record: HoldingRecord) -> None:
    try:
        holding = Holding(ticker=record.ticker, shares=st.session_state[f"shares_{record.id}"])
        updated = store.update_holding(record.id, holding)
    except (ValidationError, DuplicateTickerError, HoldingNotFoundError) as error:
        _flash("error", _describe(error))
        return
    _flash("success", f"Updated {updated.ticker} to {updated.shares} shares.")


def _delete(store: HoldingsStore, record: HoldingRecord) -> None:
    try:
        store.delete_holding(record.id)
    except HoldingNotFoundError as error:
        _flash("error", _describe(error))
        return
    _flash("success", f"Deleted {record.ticker}.")


def _load_sample(store: HoldingsStore, sample: Sequence[Holding]) -> None:
    if store.list_holdings():
        _flash("error", "The sample can only be loaded into an empty portfolio.")
        return
    for holding in sample:
        store.add_holding(holding)
    _flash("success", "Loaded the sample portfolio.")


def render_holdings_editor(store: HoldingsStore, sample: Sequence[Holding]) -> None:
    """Render the editor for `store`. All changes go through the store's validated interface."""
    st.subheader("Holdings")

    flash = st.session_state.pop(FLASH_KEY, None)
    if flash is not None:
        kind, message = flash
        (st.success if kind == "success" else st.error)(message)

    with st.form("add_holding", clear_on_submit=False):
        ticker_col, shares_col, button_col = st.columns([2, 2, 1], vertical_alignment="bottom")
        ticker_col.text_input("Ticker", key=ADD_TICKER_KEY, placeholder="e.g. AAPL")
        shares_col.text_input(
            "Shares", key=ADD_SHARES_KEY, placeholder="e.g. 10 or 2.5 (up to 6 decimals)"
        )
        button_col.form_submit_button("Add", on_click=_add, args=(store,))

    records = store.list_holdings()
    if not records:
        st.info("No holdings yet. Add one above, or start from a sample.")
        st.button("Load sample portfolio", on_click=_load_sample, args=(store, sample))
        st.caption("Illustrative share counts only, not real holdings.")
        return

    header = st.columns([2, 3, 1, 1])
    header[0].caption("Ticker")
    header[1].caption("Shares")
    for record in records:
        ticker_col, shares_col, save_col, delete_col = st.columns(
            [2, 3, 1, 1], vertical_alignment="center"
        )
        ticker_col.markdown(f"**{record.ticker}**")
        shares_col.text_input(
            f"Shares for {record.ticker}",
            value=str(record.shares),
            key=f"shares_{record.id}",
            label_visibility="collapsed",
        )
        save_col.button("Save", key=f"save_{record.id}", on_click=_save, args=(store, record))
        delete_col.button(
            "Delete", key=f"delete_{record.id}", on_click=_delete, args=(store, record)
        )
=======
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
>>>>>>> 821ccea59838dd81a7c94254e5e0b1cf088c4484
