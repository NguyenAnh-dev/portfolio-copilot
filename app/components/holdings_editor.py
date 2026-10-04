"""Holdings editor: table, add, edit, delete, and load-sample controls. UI only."""

import streamlit as st
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from copilot.db.protocol import DuplicateTickerError, HoldingNotFoundError, HoldingsStorage
from copilot.domain import Holding
from copilot.validation import TickerValidator
from sample_portfolios import replace_with_sample, sample_for_mode

_FLASH_KEY = "holdings_flash"
_SEEN_KEY = "holdings_last_rendered"
_CONFIRM_GEN_KEY = "sample_confirm_generation"
_OWN_CHANGE_KEY = "holdings_changed_by_this_page"


def _flash(kind: str, message: str) -> None:
    """Keep a message across the rerun that follows every change."""
    st.session_state[_FLASH_KEY] = (kind, message)
    st.session_state[_OWN_CHANGE_KEY] = True  # the holdings the user sees next are expected
    st.rerun()


def _show_flash() -> None:
    kind, message = st.session_state.pop(_FLASH_KEY, (None, None))
    if kind == "success":
        st.success(message)
    elif kind == "error":
        st.error(message)


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())


def _add_form(storage: HoldingsStorage, validator: TickerValidator) -> None:
    with st.form("add_holding", clear_on_submit=True):
        st.markdown("**Add a holding**")
        ticker = st.text_input("Ticker")
        shares = st.text_input("Shares", help="Up to 6 decimal places.")
        if st.form_submit_button("Add holding"):
            try:
                holding = Holding(ticker=ticker, shares=shares)
                rejection = validator.check(holding.ticker)
                if rejection is not None:
                    st.error(rejection)
                    return
                saved = storage.add_holding(holding)
            except ValidationError as exc:
                st.error(_validation_message(exc))
            except DuplicateTickerError as exc:
                st.error(str(exc))
            else:
                _flash("success", f"Added {saved.ticker}.")


def _edit_delete(
    storage: HoldingsStorage, holdings: list[Holding], validator: TickerValidator
) -> None:
    st.markdown("**Edit or delete a holding**")
    chosen = st.selectbox("Holding", holdings, format_func=lambda h: h.ticker)
    with st.form(f"edit_holding_{chosen.id}"):
        ticker = st.text_input("Ticker", value=chosen.ticker)
        shares = st.text_input("Shares", value=str(chosen.shares))
        if st.form_submit_button("Save changes"):
            try:
                edited = Holding(id=chosen.id, ticker=ticker, shares=shares)
                # Only a changed ticker is a new listing to verify; a shares edit is not.
                if edited.ticker != chosen.ticker:
                    rejection = validator.check(edited.ticker)
                    if rejection is not None:
                        st.error(rejection)
                        return
                saved = storage.update_holding(edited)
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


def _holdings_changed_since_last_render(holdings: list[Holding]) -> bool:
    """True if the saved holdings were changed behind this page's back since its last run.

    A button click reruns the whole script, so holdings read during that run are already fresh.
    The previous run's list is kept in session state to see what the user actually looked at
    when deciding to replace. The comparison includes ids and timestamps, so edits count too.
    Changes made through this page itself are expected and do not count.
    """
    previous = st.session_state.get(_SEEN_KEY)
    st.session_state[_SEEN_KEY] = holdings
    own_change = st.session_state.pop(_OWN_CHANGE_KEY, False)
    return previous is not None and previous != holdings and not own_change


def _sample_section(
    storage: HoldingsStorage, app_mode: str, has_holdings: bool, stale: bool
) -> None:
    sample = sample_for_mode(app_mode)
    st.markdown("**Sample portfolio**")
    st.caption(sample.label)
    st.dataframe(
        [{"Ticker": t, "Shares": s} for t, s in sample.positions],
        hide_index=True,
    )
    if stale:
        # A new checkbox key starts unticked: confirmation given for an older portfolio
        # must not carry over to the one now on screen.
        st.session_state[_CONFIRM_GEN_KEY] = st.session_state.get(_CONFIRM_GEN_KEY, 0) + 1
    confirmed = True
    if has_holdings:
        confirmed = st.checkbox(
            "Replace my current holdings with the sample",
            key=f"replace_sample_confirmed_{st.session_state.get(_CONFIRM_GEN_KEY, 0)}",
        )
    if stale:
        st.warning(
            "Your holdings changed since this page was last shown. Review the current holdings "
            "above, then confirm and load the sample again if you still want to replace them."
        )
    clicked = st.button("Load sample portfolio", disabled=not confirmed)
    # Even if the button is enabled (e.g. the portfolio is now empty), a click made against an
    # outdated page is not honored; the page has just been rerendered with the current state.
    if clicked and not stale:
        try:
            replace_with_sample(storage, app_mode)
        except (ValueError, SQLAlchemyError) as exc:
            st.error(f"Could not load the sample; your holdings are unchanged. ({exc})")
        else:
            _flash("success", "Sample portfolio loaded.")


def render_holdings_editor(
    storage: HoldingsStorage, app_mode: str, validator: TickerValidator
) -> None:
    st.header("Holdings")
    if app_mode == "demo":
        st.caption("Demo mode: holdings are kept only for this browser session.")
    else:
        st.caption("Holdings are saved to a local database and survive restarts.")
    _show_flash()

    holdings = storage.list_holdings()
    stale = _holdings_changed_since_last_render(holdings)
    if holdings:
        st.dataframe(
            [{"Ticker": h.ticker, "Shares": str(h.shares)} for h in holdings],
            hide_index=True,
        )
    else:
        st.info("No holdings yet. Add one below or load the sample portfolio.")

    _add_form(storage, validator)
    if holdings:
        _edit_delete(storage, holdings, validator)
    _sample_section(storage, app_mode, bool(holdings), stale)
