@AGENTS.md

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