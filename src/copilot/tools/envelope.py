"""The tool result envelope (PLAN section 7, "Tool envelope and field metadata").

    {ok, base_portfolio_hash, context, scenarios, results, fields, warnings, error}

`to_dict()` is the JSON form handed to the model. On failure `ok` is False, `error` carries a
stable code and a message, and every other field is empty: an error never carries results that
a statement could cite.

Error codes. The engine and provider codes keep the names the plan gives them (`NO_HOLDINGS`,
`DATA_UNAVAILABLE`, `INSUFFICIENT_HISTORY`, `UNKNOWN_TICKER`, `NOT_HELD`, `INVALID_AMOUNT`). Three
codes are the tool layer's own: `UNKNOWN_TOOL`, `INVALID_ARGUMENTS` and `CALCULATION_ERROR` (a
figure that cannot be represented, for example an absurd share count).
"""

from dataclasses import dataclass, field

from copilot.engine.alignment import (
    DATA_UNAVAILABLE,
    INSUFFICIENT_HISTORY,
    EngineWarning,
)
from copilot.engine.context import AnalysisContext
from copilot.engine.reallocation import INVALID_AMOUNT, NOT_HELD
from copilot.tools.field_metadata import FieldMeta

UNKNOWN_TOOL = "UNKNOWN_TOOL"
INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
NO_HOLDINGS = "NO_HOLDINGS"
UNKNOWN_TICKER = "UNKNOWN_TICKER"
CALCULATION_ERROR = "CALCULATION_ERROR"

ERROR_CODES = frozenset(
    {
        UNKNOWN_TOOL,
        INVALID_ARGUMENTS,
        NO_HOLDINGS,
        UNKNOWN_TICKER,
        CALCULATION_ERROR,
        DATA_UNAVAILABLE,
        INSUFFICIENT_HISTORY,
        NOT_HELD,
        INVALID_AMOUNT,
    }
)

MAX_MESSAGE_LENGTH = 300


def short(text: str) -> str:
    """A message safe to return: one line, at most `MAX_MESSAGE_LENGTH` characters."""
    text = " ".join(str(text).split())
    if len(text) <= MAX_MESSAGE_LENGTH:
        return text
    return text[: MAX_MESSAGE_LENGTH - 1] + "…"


@dataclass(frozen=True)
class ToolError:
    code: str
    message: str

    def __post_init__(self) -> None:
        if self.code not in ERROR_CODES:
            raise ValueError(f"unknown error code {self.code!r}")


@dataclass(frozen=True)
class ScenarioInfo:
    scenario_hash: str
    label: str


@dataclass(frozen=True, eq=False)
class ToolResult:
    ok: bool
    base_portfolio_hash: str | None = None
    context: AnalysisContext | None = None
    scenarios: dict[str, ScenarioInfo] = field(default_factory=dict)
    results: dict = field(default_factory=dict)
    fields: dict[str, FieldMeta] = field(default_factory=dict)
    warnings: tuple[EngineWarning, ...] = ()
    error: ToolError | None = None

    def __post_init__(self) -> None:
        if self.ok == (self.error is not None):
            raise ValueError("a result is ok exactly when it has no error")

    @classmethod
    def failure(cls, code: str, message: str) -> "ToolResult":
        return cls(ok=False, error=ToolError(code, short(message)))

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "base_portfolio_hash": self.base_portfolio_hash,
            "context": None if self.context is None else _context_dict(self.context),
            "scenarios": {
                scenario_id: {"scenario_hash": info.scenario_hash, "label": info.label}
                for scenario_id, info in self.scenarios.items()
            },
            "results": self.results,
            "fields": {
                path: {
                    "metric": meta.metric,
                    "unit": meta.unit,
                    "scenario_id": meta.scenario_id,
                    "window_kind": meta.window_kind,
                }
                for path, meta in self.fields.items()
            },
            "warnings": [{"code": w.code, "message": w.message} for w in self.warnings],
            "error": None
            if self.error is None
            else {"code": self.error.code, "message": self.error.message},
        }


def _context_dict(context: AnalysisContext) -> dict:
    performance, risk = context.performance_window, context.risk_window
    return {
        "context_id": context.context_id,
        "valuation_session": context.valuation_session.isoformat(),
        "performance_window": None
        if performance is None
        else {
            "start": performance.start.isoformat(),
            "end": performance.end.isoformat(),
            "sessions": performance.sessions,
        },
        "risk_window": None
        if risk is None
        else {
            "start": risk.start.isoformat(),
            "end": risk.end.isoformat(),
            "observations": risk.observations,
        },
        "benchmark": context.benchmark,
        "data_version": [
            {
                "ticker": d.ticker,
                "fetch_id": d.fetch_id,
                "source": d.source,
                "fetched_at": d.fetched_at.isoformat(),
            }
            for d in context.data_version
        ],
        "assumptions": list(context.assumptions),
    }
