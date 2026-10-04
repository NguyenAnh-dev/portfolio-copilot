# Task 1.4 manual check: holdings editor, local mode

- **Date:** 2026-10-04
- **Verify step from the plan:** "Manual: add, edit, delete, restart (local)"
- **Setup:** `APP_MODE=local`, `uv run streamlit run app/streamlit_app.py`, fresh database (no
  `data/portfolio.db` beforehand), driven in Microsoft Edge by an ephemeral Playwright script
  (not a project dependency). The script also read `data/portfolio.db` directly after each step.
- **Tree under test:** the repaired merge of the two Task 1.1–1.4 histories (the task-1.2 PR
  lineage for the domain, DB layer and editor, plus Task 2.1 and the ASCII ticker check).
- **Cleanup:** the test `data/` folder was deleted afterwards. It is gitignored.
- **History:** an earlier run (2026-10-03) was made against the pre-merge editor and was replaced
  by this one, because the merged editor is a different implementation.

## Add, edit, delete, restart

| # | Action | Observed | Database after |
|---|---|---|---|
| 1 | Open the app | "Holdings are saved to a local database and survive restarts." caption; "No holdings yet" | none |
| 2 | Add ticker ` tsla ` with 10.5 shares | "Added TSLA." | TSLA 10.5 |
| 3 | Add AAPL with 5 shares | "Added AAPL." | AAPL 5, TSLA 10.5 |
| 4 | Try to add MSFT with 1.1234567 shares | Error mentions decimal places; nothing saved | unchanged |
| 5 | Try to add ticker `ß` with 1 share | Error mentions ASCII; nothing saved | unchanged |
| 6 | Edit AAPL shares to 7, press "Save changes" | "Updated AAPL." | AAPL 7, TSLA 10.5 |
| 7 | Delete AAPL | "Deleted AAPL." | TSLA 10.5 |
| 8 | Stop the server, start it again, open the app in a new browser page | Edit field for TSLA shows 10.5; a "Delete TSLA" button exists | TSLA 10.5 |

The holdings table is drawn on a canvas, so its contents are not in the page text. Step 8 was
judged from the edit field, the delete button and the database rows, not from the table.

Also observed after the restart: "Load sample portfolio" is present but disabled until "Replace my
current holdings with the sample" is ticked.

**Result:** steps 1–8 behaved as expected. Shares were stored as exact text (for example `10.5`),
and the padded lowercase ticker was normalized to `TSLA`.

## Stale page: sample replacement after holdings changed elsewhere

Same setup (fresh database, a new server), two Edge pages open on one database.

| # | Action | Observed | Database after |
|---|---|---|---|
| S1 | Page A: add TSLA 1, tick "Replace my current holdings with the sample" | "Load sample portfolio" enabled | TSLA 1 |
| S2 | Page B: add ZZZ 3 | "Added ZZZ." | TSLA 1, ZZZ 3 |
| S3 | Page A: click "Load sample portfolio" | Warning "Your holdings changed since this page was last shown..."; checkbox unticked again | unchanged |
| S4 | Page A: tick the checkbox again, click "Load sample portfolio" | "Sample portfolio loaded." | AAPL 10, MSFT 5 |

**Result:** S1–S4 behaved as expected. S4 is the only browser run of sample loading: it replaced
existing holdings after explicit confirmation, in local mode.

## Not covered by a browser run

- Loading the sample into an *empty* portfolio (automated `AppTest` flows only).
- Demo mode (automated `AppTest` flows only).
- The "This database requires migration" message. It is checked by automated `AppTest` flows on
  synthetic temporary databases only; it was deliberately not run against `data/portfolio.db`.
- Any browser other than Edge.
