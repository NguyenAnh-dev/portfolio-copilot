"""The assistant layer: answer schema, verifier, statement renderer and wording lint."""

from copilot.agent.render import RenderedStatement, render_statements
from copilot.agent.statements import ComposeAnswer, parse_answer
from copilot.agent.verifier import VerificationError, VerificationReport, verify
from copilot.agent.wording import WordingFlag, lint_wording

__all__ = [
    "ComposeAnswer",
    "RenderedStatement",
    "VerificationError",
    "VerificationReport",
    "WordingFlag",
    "lint_wording",
    "parse_answer",
    "render_statements",
    "verify",
]
