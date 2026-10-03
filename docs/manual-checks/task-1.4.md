# Task 1.4 manual check: holdings editor, local mode

- **Date:** 2026-10-03
- **Verify step from the plan:** "Manual: add, edit, delete, restart (local)"
- **Setup:** `APP_MODE=local`, `uv run streamlit run app/streamlit_app.py`, fresh database (no
  `data/portfolio.db` beforehand), driven in Microsoft Edge by an ephemeral Playwright script
  (not a project dependency). The script also read `data/portfolio.db` directly after each step.
- **Cleanup:** the test `data/` folder was deleted afterwards. It is gitignored.

| # | Action | Observed | Database after |
|---|---|---|---|
| 1 | Open the app | Caption "Local mode: holdings are saved to data/portfolio.db on this machine."; "No holdings yet" and the sample button | none |
| 2 | Add ticker ` tsla ` with 10.5 shares | "Added TSLA."; row TSLA with 10.5 | TSLA 10.5 |
| 3 | Add AAPL with 5 shares | "Added AAPL." | AAPL 5, TSLA 10.5 |
| 4 | Try to add MSFT with 1.1234567 shares | Error mentions "at most 6 decimal places"; typed values kept; nothing saved | unchanged |
| 5 | Edit TSLA shares to 12.25, press Save | "Updated TSLA to 12.25 shares." | AAPL 5, TSLA 12.25 |
| 6 | Delete AAPL | "Deleted AAPL." | TSLA 12.25 |
| 7 | Stop the server and start it again, open the app in a new browser page | TSLA shown with 12.25 shares; AAPL absent | TSLA 12.25 |

**Result:** all steps behaved as expected. Shares were stored as exact text (for example `12.25`),
and the lowercase, padded ticker was normalized to `TSLA`.

**Not covered here:** the "Load sample portfolio" button (covered by automated tests only), and
a browser other than Edge.
