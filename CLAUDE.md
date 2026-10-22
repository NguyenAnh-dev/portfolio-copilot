# Portfolio Copilot — Project Instructions

## Source of truth
- Read docs/PLAN.md and its progress checklist before starting a task.
- Read docs/notes.md, if it exists, for previous implementation decisions.
- Follow the approved plan's architecture, scope, and acceptance criteria.
- These instructions govern the development workflow, including user
  approval and Git actions.
- If the plan contains an error or a material change is needed, explain
  the issue and proposed solution, then wait for approval before
  implementing that change.

## Task scope
- Implement only the numbered task explicitly requested by the user.
- If ambiguity materially affects the task's scope or behavior, ask
  before implementing the ambiguous part.
- Read relevant existing code before editing.
- Avoid unrelated changes, refactoring, and additional features.
- Dependencies explicitly specified in the approved plan may be added
  when needed for the current task. Ask before adding any others.
- Stop after completing the requested task.

## Architecture
- src/copilot/ must never import streamlit.
- Financial calculations belong in deterministic application code.
- Keep calculation logic separate from the UI and LLM integration.
- Hypothetical scenarios must not modify saved holdings.

## Data integrity
- Never fabricate, forward-fill, interpolate, or substitute missing real
  market prices. Follow the data rules in docs/PLAN.md section 6.
- Synthetic price data is allowed for explicitly labeled demos and tests.
- Financial figures must come from validated inputs or deterministic
  application results.
- Preserve the dates, data sources, assumptions, and scenario context
  needed to interpret each result.

## AI layer
- Tools may call approved calculation and data-retrieval functions.
  Internal market-data cache updates are allowed.
- Tools must not modify saved holdings, execute arbitrary code, or run
  model-generated SQL.
- In chat, analytical figures must appear only in app-rendered verified
  statements or tables, never in model-written text.
- Before/after comparisons must use matching dates, data versions, and
  calculation assumptions. Prefer values from the same simulation result.
- Keep AI explanations separate from verified statements. Do not claim
  that structural verification guarantees the explanation is correct.

## Testing and verification
- For financial calculation tasks in milestone 3, write independent,
  hand-checkable test cases and expected results first.
- Show those cases to the user and wait for approval before writing
  the calculation implementation.
- For other tasks, run the relevant tests and acceptance checks.
- Never weaken, delete, or bypass required tests to make a task pass.
- Do not change approved expected values or tolerances without approval.
  If a test seems wrong, explain why and wait for approval.
- The default test suite must run offline.
- Live provider tests and live LLM evaluations must be explicitly invoked.
  Skipping these optional checks during an offline run is expected.
- Report what passed, failed, or could not be verified.
- Never claim that a check passed unless it was actually run successfully.
- Never mark implementation complete while required implementation checks
  remain unresolved.

## Security
- Never hardcode, print, or log API keys.
- Never commit .env, .streamlit/secrets.toml, database files, or other secrets.
- Never commit real Yahoo/yfinance price data.
- Provider-response fixtures must use fully synthetic values while
  reproducing the response structure needed for testing.
- Keep synthetic demo data clearly distinguishable from real market data.

## Git workflow
- Do not commit, push, or merge unless the user explicitly asks.
- The user reviews and commits each task.
- If a task includes a commit or push in its acceptance criteria, complete
  and verify the implementation, then report the Git action as pending.
- Do not mark a user-owned Git action complete until it is confirmed.
- Do not discard or overwrite unrelated existing changes.

## Completion and handoff
After implementing the requested task:
1. Summarize what changed and why.
2. Report verification results and any remaining limitations.
3. Report the task as "ready for review". Do not tick it in docs/PLAN.md
   or append to docs/notes.md until the user confirms the review passed.
   When told to finalize, tick that individual task (splitting grouped
   IDs) and append the 3–4 notes lines.
4. Append 3–4 lines to docs/notes.md containing:
   - Task ID and what was built.
   - The key concept or implementation decision.
   - Verification status or a remaining limitation.
   - One interview question about the work.
5. Identify the next task, then stop and wait for the user.
## Roles
- Claude Code is the implementer. Codex is the reviewer.
- If the user asks you to review, follow docs/REVIEWER.md instead of
  the Task scope and Completion sections. As reviewer, never modify files.
## Reviewer response requirements
- End every review and re-review with an "Instructions for the implementer"
  block that the user can copy and paste to Claude Code. Never omit it,
  including for passing reviews or when verification is blocked.
- State the task ID, required fixes or missing evidence, and verification
  steps. Keep optional improvements separate from required fixes.
- Tell the implementer to preserve approved tests, expected values, and
  tolerances, and to follow any required test-approval step before changing
  financial calculations. Do not authorize unrelated work or Git actions.
- If no fixes are needed, say so in the block and tell the implementer to
  wait for the user's confirmation before finalizing the task.
## Commands
- Run tests: uv run pytest
- Lint: uv run ruff check .
- Run the app: uv run streamlit run app/streamlit_app.py
## Review handoff
- After implementing a task, run scripts/review_checks.ps1 to regenerate
  review_output.txt against the final working tree.
- Inspect the output. Resolve required check failures before requesting review.
- If any implementation or test file changes afterward, regenerate the evidence.
- Report the task ID, changed files, verification results, and limitations.
- Mark the task "ready for review"; do not tick the plan or append completion
  notes until the user confirms the review passed.
- Do not commit, push, or merge unless explicitly requested.

## Claude Code specifics
- You are the implementer. Codex reviews your work, so never describe
  your own task as approved or passing review. Report it as
  "ready for review."
- When I paste a review report, fix only the blocking issues listed in
  it. Do not edit approved tests or expected values to make them pass.
  Then report "ready for re-review" and stop.
- If a review finding seems wrong, explain why and wait for my decision
  instead of ignoring it or arguing in code.
- After /clear or a new session, re-read docs/PLAN.md, the progress
  checklist, and docs/notes.md before doing anything.
- This is a Windows machine using PowerShell. Don't assume bash
  commands. Run Python through uv (for example, uv run pytest).
## Environment
- Windows with PowerShell. Python is managed with uv.