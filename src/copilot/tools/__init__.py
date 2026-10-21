"""The tool layer: validated arguments, read-only handlers, and the result envelope."""

from copilot.tools.envelope import ToolError, ToolResult
from copilot.tools.handlers import ToolDeps
from copilot.tools.registry import TOOL_NAMES, ToolRegistry

__all__ = ["TOOL_NAMES", "ToolDeps", "ToolError", "ToolRegistry", "ToolResult"]
