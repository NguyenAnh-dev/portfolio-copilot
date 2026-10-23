"""The assistant layer: answer schema, verifier, statement renderer, wording lint and agent loop."""

from copilot.agent.client import make_client
from copilot.agent.loop import AgentTurn, ToolCall, answer
from copilot.agent.render import RenderedStatement, render_statements
from copilot.agent.statements import ComposeAnswer, parse_answer
from copilot.agent.verifier import VerificationError, VerificationReport, verify
from copilot.agent.wording import WordingFlag, lint_wording

__all__ = [
    "AgentTurn",
    "ComposeAnswer",
    "RenderedStatement",
    "ToolCall",
    "VerificationError",
    "VerificationReport",
    "WordingFlag",
    "answer",
    "lint_wording",
    "make_client",
    "parse_answer",
    "render_statements",
    "verify",
]
