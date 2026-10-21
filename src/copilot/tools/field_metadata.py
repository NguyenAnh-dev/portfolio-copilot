"""Field metadata for tool results (PLAN section 7, "Tool envelope and field metadata").

Every numeric value in a tool's `results` has a `FieldMeta` entry in the envelope's `fields`,
keyed by the value's path: the keys joined with ".", list positions as their index
("after.risk_contribution.TSLA", "trades.0.proceeds"). A path is only ever compared whole, so a
key that contains a dot ("EVCO.DEMO") is not a problem.

A value the engine could not provide is `null` in `results` (PLAN section 6, edge cases), written
with `add_null`: it has no metadata, because it is not a figure, so it cannot be cited, and the
envelope's warnings say why it is missing. `iter_null_paths` lists those leaves.

Citable fields. A field may be cited by a statement only if it exists in `results`, has a
metadata entry that matches the statement, and resolves to a finite number. A `null` therefore
never qualifies (it has no metadata and is not a number); a verifier must reject it.

`FieldCollector` is the only way a handler writes a number: `add` places the value in `results`
and records its metadata in the same call, so a number cannot be added without metadata.
`iter_numeric_paths` walks finished results independently, and the tests use it to check that
every numeric leaf has an entry and every entry has a leaf.

Metric names. The metric is the quantity, with the ticker appended for a per-ticker value
("annualized_volatility", "weight.TSLA", "risk_contribution.TSLA"), so a swapped ticker is a
swapped metric. The same metric has the same name in every scenario; only `scenario_id` differs.

Units. "pct" is a fraction that the renderer shows as a percentage (0.248 is 24.8%), "usd" is
dollars, "shares" a share count, "ratio" a plain number (beta, correlation, HHI), "positions" the
effective number of positions, "count" an observation count. Values are the engine's, unrounded.

Window kinds. "valuation" is a value taken on the valuation session (prices, values, weights,
concentration), "risk" is computed over the risk window and "performance" over the performance
window; the dates are in the envelope's context.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass

UNITS = frozenset({"pct", "usd", "shares", "ratio", "positions", "count"})
WINDOW_KINDS = frozenset({"valuation", "risk", "performance"})

Segment = str | int


@dataclass(frozen=True)
class FieldMeta:
    metric: str
    unit: str
    scenario_id: str
    window_kind: str

    def __post_init__(self) -> None:
        if not self.metric:
            raise ValueError("metric must not be empty")
        if self.unit not in UNITS:
            raise ValueError(f"unknown unit {self.unit!r}")
        if self.window_kind not in WINDOW_KINDS:
            raise ValueError(f"unknown window kind {self.window_kind!r}")
        if not self.scenario_id:
            raise ValueError("scenario_id must not be empty")


def path_text(path: tuple[Segment, ...]) -> str:
    return ".".join(str(segment) for segment in path)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


class FieldCollector:
    """Builds `results` and `fields` together."""

    def __init__(self) -> None:
        self.results: dict = {}
        self.fields: dict[str, FieldMeta] = {}

    def add(
        self,
        path: tuple[Segment, ...],
        value: int | float,
        *,
        metric: str,
        unit: str,
        scenario_id: str,
        window_kind: str,
    ) -> None:
        if not _is_number(value):
            raise TypeError(f"{path_text(path)}: a numeric field needs an int or float")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{path_text(path)}: a numeric field must be finite")
        meta = FieldMeta(metric, unit, scenario_id, window_kind)
        key = path_text(path)
        if key in self.fields:
            raise ValueError(f"duplicate field path {key}")
        self._place(path, value)
        self.fields[key] = meta

    def add_null(self, path: tuple[Segment, ...]) -> None:
        """An unavailable value: `null`, with no metadata because it is not a figure."""
        self._place(path, None)

    def add_text(self, path: tuple[Segment, ...], value: str | bool) -> None:
        """A non-numeric leaf (a ticker, a flag). Numbers must go through `add`."""
        if not isinstance(value, str | bool):
            raise TypeError(f"{path_text(path)}: add_text takes a str or bool")
        self._place(path, value)

    def _place(self, path: tuple[Segment, ...], value: object) -> None:
        if not path:
            raise ValueError("a path needs at least one key")
        container: dict | list = self.results
        for here, following in zip(path, path[1:], strict=False):
            child = self._child(container, here, [] if isinstance(following, int) else {})
            container = child
        self._set(container, path[-1], value, path)

    @staticmethod
    def _child(container: dict | list, key: Segment, fresh: dict | list) -> dict | list:
        if isinstance(container, list):
            if not isinstance(key, int) or key > len(container):
                raise ValueError(f"list positions must be consecutive from 0, got {key!r}")
            if key == len(container):
                container.append(fresh)
            return container[key]
        if isinstance(key, int):
            raise ValueError(f"an integer key {key} needs a list, not a dict")
        return container.setdefault(key, fresh)

    @staticmethod
    def _set(container: dict | list, key: Segment, value: object, path: tuple[Segment, ...]):
        if isinstance(container, list):
            if not isinstance(key, int) or key != len(container):
                raise ValueError(f"list positions must be consecutive from 0, got {key!r}")
            container.append(value)
            return
        if isinstance(key, int):
            raise ValueError(f"an integer key {key} needs a list, not a dict")
        if key in container:
            raise ValueError(f"duplicate path {path_text(path)}")
        container[key] = value


def iter_null_paths(results: object, prefix: tuple[Segment, ...] = ()) -> Iterator[str]:
    """The path of every `null` leaf: a value the engine could not provide."""
    if isinstance(results, dict):
        for key, child in results.items():
            yield from iter_null_paths(child, (*prefix, key))
    elif isinstance(results, list):
        for index, child in enumerate(results):
            yield from iter_null_paths(child, (*prefix, index))
    elif results is None:
        yield path_text(prefix)


def iter_numeric_paths(results: object, prefix: tuple[Segment, ...] = ()) -> Iterator[str]:
    """The path of every int or float leaf (booleans are not numbers)."""
    if isinstance(results, dict):
        for key, child in results.items():
            yield from iter_numeric_paths(child, (*prefix, key))
    elif isinstance(results, list):
        for index, child in enumerate(results):
            yield from iter_numeric_paths(child, (*prefix, index))
    elif _is_number(results):
        yield path_text(prefix)
