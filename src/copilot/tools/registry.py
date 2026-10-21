"""The tool registry and `dispatch` (PLAN section 7; section 5, "Application interfaces").

`ToolRegistry.dispatch(name, args) -> ToolResult` never raises for a bad call: an unknown tool, a
non-mapping or invalid argument set, an empty portfolio, a provider failure or an engine error each
come back as an envelope with `ok` False and a stable error code. Only the four read-only tools in
`TOOL_NAMES` exist; there is no write, code or SQL tool, and an unknown name is rejected before
anything else is looked at.

Order of checks: tool name, then argument validation (no data is touched), then the holdings
snapshot (`NO_HOLDINGS`), then the handler.

Scenario numbering. One registry belongs to one conversation. Its counter numbers the hypothetical
scenarios `simulate_reallocation` creates: the first successful simulation is "realloc:1", the next
"realloc:2", and so on, so a follow-up never reuses an earlier scenario's id. A call that fails
does not use up a number, and the other tools never do. The counter numbers scenarios only; it is
the registry's one piece of state and has nothing to do with the saved holdings, which are read
once per call and never written. A new conversation needs a new registry.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from copilot.tools import handlers
from copilot.tools.envelope import (
    INVALID_ARGUMENTS,
    NO_HOLDINGS,
    UNKNOWN_TOOL,
    ToolResult,
)
from copilot.tools.handlers import Call, ToolDeps
from copilot.tools.schemas import (
    AnalyzePortfolioRiskArgs,
    CompareWithBenchmarkArgs,
    GetPortfolioSummaryArgs,
    SimulateReallocationArgs,
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    handler: Callable[[Call, BaseModel], ToolResult]
    numbers_scenarios: bool = False


_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "get_portfolio_summary",
        "Current holdings with shares, price, value and weight, and the total value, at the "
        "latest valuation session.",
        GetPortfolioSummaryArgs,
        handlers.get_portfolio_summary,
    ),
    ToolSpec(
        "analyze_portfolio_risk",
        "Hypothetical historical metrics of today's weights over a lookback: volatility, return, "
        "max drawdown, position concentration, risk contribution versus weight, most correlated "
        "pairs and data coverage.",
        AnalyzePortfolioRiskArgs,
        handlers.analyze_portfolio_risk,
    ),
    ToolSpec(
        "compare_with_benchmark",
        "The portfolio and a benchmark side by side over a lookback, with beta and correlation. "
        "The benchmark defaults to the portfolio's own.",
        CompareWithBenchmarkArgs,
        handlers.compare_with_benchmark,
    ),
    ToolSpec(
        "simulate_reallocation",
        "What-if: sell part of a holding and buy another ticker, before and after on identical "
        "dates. Works on an in-memory copy; saved holdings are never changed.",
        SimulateReallocationArgs,
        handlers.simulate_reallocation,
        numbers_scenarios=True,
    ),
)
_BY_NAME = {spec.name: spec for spec in _SPECS}
TOOL_NAMES = tuple(_BY_NAME)


def _echo(text: str, limit: int = 40) -> str:
    """A caller-supplied name, cut so the message still lists the available tools."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in e['loc']) or 'arguments'}: "
        f"{e['msg'].removeprefix('Value error, ')}"
        for e in exc.errors()
    )


class ToolRegistry:
    def __init__(self, deps: ToolDeps) -> None:
        self._deps = deps
        self._scenarios = 0

    @property
    def scenarios_created(self) -> int:
        """How many hypothetical scenarios this conversation has created."""
        return self._scenarios

    def definitions(self) -> list[dict]:
        """The tools as the model sees them: name, description and JSON input schema."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.args.model_json_schema(),
            }
            for spec in _SPECS
        ]

    def dispatch(self, name: str, args: Mapping | None = None) -> ToolResult:
        spec = _BY_NAME.get(name) if isinstance(name, str) else None
        if spec is None:
            shown = _echo(name) if isinstance(name, str) else type(name).__name__
            return ToolResult.failure(
                UNKNOWN_TOOL, f"Unknown tool {shown!r}. Available tools: {', '.join(TOOL_NAMES)}."
            )
        if args is None:
            args = {}
        if not isinstance(args, Mapping):
            return ToolResult.failure(
                INVALID_ARGUMENTS,
                f"{name}: arguments must be an object, not {type(args).__name__}.",
            )
        try:
            parsed = spec.args.model_validate(dict(args))
        except ValidationError as exc:
            return ToolResult.failure(INVALID_ARGUMENTS, f"{name}: {_validation_message(exc)}")

        holdings = tuple(self._deps.get_holdings())
        if not holdings:
            return ToolResult.failure(NO_HOLDINGS, "There are no saved holdings to analyze.")
        call = Call(self._deps, holdings, self._deps.clock(), self._scenarios + 1)
        result = spec.handler(call, parsed)
        if result.ok and spec.numbers_scenarios:
            self._scenarios += 1
        return result
