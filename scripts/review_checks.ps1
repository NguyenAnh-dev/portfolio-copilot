# scripts/review_checks.ps1
# Gathers evidence for the Codex reviewer. Run from the repo root:
#   powershell -ExecutionPolicy Bypass -File scripts\review_checks.ps1
# Writes review_output.txt (add it to .gitignore).

$ErrorActionPreference = "Continue"
$out = "review_output.txt"
Set-Content -Path $out -Value "Review evidence generated $(Get-Date -Format s)"

function Section {
    param([string]$Title, [scriptblock]$Cmd)
    Add-Content -Path $out -Value ""
    Add-Content -Path $out -Value "=== $Title ==="
    try {
        $result = & $Cmd *>&1 | Out-String
        if ([string]::IsNullOrWhiteSpace($result)) { $result = "(no output)" }
        Add-Content -Path $out -Value $result
    } catch {
        Add-Content -Path $out -Value "ERROR: $_"
    }
}

# --- Scope ---
Section "git status (short)"                 { git status --short }
Section "untracked files"                    { git ls-files --others --exclude-standard }
Section "git diff --stat (unstaged)"         { git diff --stat }
Section "git diff --cached --stat (staged)"  { git diff --cached --stat }
Section "pyproject.toml diff, unstaged (new dependencies?)" { git diff -- pyproject.toml }
Section "pyproject.toml diff, staged (new dependencies?)"   { git diff --cached -- pyproject.toml }

# --- Checks ---
Section "pytest"                             { uv run pytest }
Section "ruff check"                         { uv run ruff check . }

# --- Rule scans (git grep --untracked also covers new files) ---
Section "streamlit in src/ (expect no output)"          { git grep --untracked -n -i "streamlit" -- src }
Section "fill/interpolate in src/ (expect no output)"   { git grep --untracked -n -E "ffill|bfill|fillna|interpolate" -- src }
Section "skip/xfail in tests/ (each hit must be intentional)" { git grep --untracked -n -E "skip|xfail" -- tests }
Section "network libraries in tests/ (must be opt-in/live only)" { git grep --untracked -n -E "yfinance|requests|anthropic" -- tests }
Section "possible API keys (expect no output)"          { git grep --untracked -n -i "sk-ant" }
Section "forbidden files tracked or untracked (expect no output)" { git ls-files --cached --others --exclude-standard | Select-String -Pattern "\.env$|secrets\.toml|\.db$|\.sqlite" }

# --- Tests: edits to existing test files ---
Section "git diff of tests/, unstaged (edits to existing tests)" { git diff -- tests }
Section "git diff of tests/, staged (edits to existing tests)"   { git diff --cached -- tests }

Write-Host "Wrote $out"
