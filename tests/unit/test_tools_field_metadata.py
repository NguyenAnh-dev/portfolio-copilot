import pytest
from tools_support import assert_close

from copilot.tools.field_metadata import (
    FieldCollector,
    FieldMeta,
    iter_null_paths,
    iter_numeric_paths,
)


def _add(collector, path, value, **overrides):
    kwargs = {"metric": "m", "unit": "pct", "scenario_id": "current", "window_kind": "risk"}
    collector.add(path, value, **{**kwargs, **overrides})


def test_add_places_the_value_and_records_its_metadata():
    c = FieldCollector()
    _add(c, ("after", "risk_contribution", "EVCO.DEMO"), 0.25, metric="risk_contribution.EVCO.DEMO")

    assert_close(c.results, {"after": {"risk_contribution": {"EVCO.DEMO": 0.25}}})
    assert c.fields == {
        "after.risk_contribution.EVCO.DEMO": FieldMeta(
            "risk_contribution.EVCO.DEMO", "pct", "current", "risk"
        )
    }


def test_list_positions_are_indexes_in_the_path():
    c = FieldCollector()
    _add(c, ("trades", 0, "proceeds"), 4000.0, unit="usd")
    _add(c, ("trades", 1, "proceeds"), 10.0, unit="usd")

    assert_close(c.results, {"trades": [{"proceeds": 4000.0}, {"proceeds": 10.0}]})
    assert set(c.fields) == {"trades.0.proceeds", "trades.1.proceeds"}


def test_the_walker_finds_exactly_the_paths_the_collector_recorded():
    c = FieldCollector()
    _add(c, ("a",), 1)
    _add(c, ("b", "x.y"), 2.5)
    _add(c, ("t", 0, "p"), 3.0)
    c.add_text(("flag",), True)
    c.add_text(("t", 0, "name"), "SPY")

    assert set(iter_numeric_paths(c.results)) == set(c.fields) == {"a", "b.x.y", "t.0.p"}


def test_booleans_and_strings_are_not_numeric_leaves():
    assert list(iter_numeric_paths({"flag": True, "name": "SPY", "n": None})) == []
    assert list(iter_numeric_paths({"n": 0, "x": 0.0})) == ["n", "x"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_figure_is_refused(value):
    with pytest.raises(ValueError, match="finite"):
        _add(FieldCollector(), ("x",), value)


@pytest.mark.parametrize("value", [True, "0.5", None])
def test_a_non_number_cannot_be_added_as_a_figure(value):
    with pytest.raises(TypeError):
        _add(FieldCollector(), ("x",), value)


def test_a_duplicate_path_is_refused():
    c = FieldCollector()
    _add(c, ("x",), 1.0)
    with pytest.raises(ValueError, match="duplicate"):
        _add(c, ("x",), 2.0)
    assert_close(c.results, {"x": 1.0})


def test_text_cannot_smuggle_a_number_past_the_metadata():
    with pytest.raises(TypeError):
        FieldCollector().add_text(("x",), 1.5)


def test_list_positions_must_be_consecutive():
    with pytest.raises(ValueError, match="consecutive"):
        _add(FieldCollector(), ("t", 1, "p"), 1.0)


@pytest.mark.parametrize(
    "override",
    [
        {"unit": "percent"},
        {"window_kind": "daily"},
        {"metric": ""},
        {"scenario_id": ""},
    ],
)
def test_metadata_with_an_unknown_unit_window_or_empty_name_is_refused(override):
    with pytest.raises(ValueError):
        _add(FieldCollector(), ("x",), 1.0, **override)


def test_an_unavailable_value_is_a_null_leaf_with_no_metadata():
    c = FieldCollector()
    _add(c, ("risk_contribution", "A"), 0.5, metric="risk_contribution.A")
    c.add_null(("risk_contribution", "B"))

    assert_close(c.results, {"risk_contribution": {"A": 0.5, "B": None}})
    assert set(c.fields) == {"risk_contribution.A"}
    assert list(iter_null_paths(c.results)) == ["risk_contribution.B"]
    assert list(iter_numeric_paths(c.results)) == ["risk_contribution.A"]


def test_the_null_walker_ignores_numbers_booleans_and_text():
    assert list(
        iter_null_paths({"a": 0, "b": False, "c": "", "d": [1, None], "e": {"f": None}})
    ) == [
        "d.1",
        "e.f",
    ]


def test_a_null_cannot_reuse_a_path():
    c = FieldCollector()
    c.add_null(("x",))
    with pytest.raises(ValueError, match="duplicate"):
        _add(c, ("x",), 1.0)
