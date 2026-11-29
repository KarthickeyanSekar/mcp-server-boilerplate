"""Tool surface snapshot gate: `tools/list` may not change by accident (decision 0013)."""

from __future__ import annotations

import warnings
from typing import Any

import pytest

from tests.tool_surface import capture, diff, load, surfaces

UPDATE = "Run `.venv/bin/python -m tests.update_tool_snapshots`, review the diff and add a CHANGELOG entry."


@pytest.mark.parametrize("name", sorted(surfaces()))
def test_tool_surface_matches_snapshot(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = load(name)
    assert snapshot is not None, f"tests/snapshots/{name}.json is missing. {UPDATE}"
    current = capture(surfaces()[name], monkeypatch)
    d = diff(snapshot["tools"], current["tools"])
    sdk = ""
    if snapshot["mcp_version"] != current["mcp_version"]:
        sdk = (f"\nNote: mcp SDK changed {snapshot['mcp_version']} -> {current['mcp_version']}; "
               "some differences may come from SDK serialisation rather than your code.")
    if d.breaking:
        pytest.fail("Breaking tool surface change:\n  " + "\n  ".join(d.breaking + d.changed)
                    + "\nThis needs a major version bump and a **Breaking** CHANGELOG section "
                    "(docs/versioning.md). If intended: " + UPDATE + sdk)
    if d.changed:
        pytest.fail("Tool surface changed:\n  " + "\n  ".join(d.changed) + "\n" + UPDATE + sdk)
    if d.descriptions:
        warnings.warn("Tool descriptions changed (" + ", ".join(d.descriptions) + "). They change model "
                      "behaviour: rerun the paid evals before release, then " + UPDATE, stacklevel=1)


# ---- the classifier ---------------------------------------------------------

def _tool(props: dict[str, Any] | None = None, required: list[str] | None = None,
          out: dict[str, Any] | None = None, desc: str = "d", read_only: bool = True) -> dict[str, Any]:
    return {"description": desc, "annotations": {"readOnlyHint": read_only},
            "inputSchema": {"type": "object", "properties": props if props is not None else {"q": {"type": "string"}},
                            "required": required if required is not None else ["q"]},
            "outputSchema": out or {"type": "object", "properties": {"total": {"type": "integer"}},
                                    "required": ["total"]}}


def _diff(old: dict[str, Any], new: dict[str, Any]) -> Any:
    return diff({"t": old}, {"t": new})


def test_identical_is_empty() -> None:
    assert _diff(_tool(), _tool()).empty


def test_removed_tool_is_breaking_and_added_is_changed() -> None:
    d = diff({"a": _tool()}, {"b": _tool()})
    assert d.breaking == ["a: tool removed or renamed"] and d.changed == ["b: tool added"]


def test_description_only_is_flagged_separately() -> None:
    d = _diff(_tool(), _tool(desc="new"))
    assert d.descriptions == ["t: description"] and not d.breaking and not d.changed


def test_argument_description_is_description_only() -> None:
    d = _diff(_tool(), _tool(props={"q": {"type": "string", "description": "x"}}))
    assert d.descriptions == ["t.input.q: description"] and not d.breaking and not d.changed


@pytest.mark.parametrize(("props", "required", "expected"), [
    ({}, [], "t.input.q: argument removed"),
    ({"q": {"type": "string"}, "n": {"type": "integer"}}, ["q", "n"], "t.input.n: new required argument"),
    ({"q": {"type": "string", "maxLength": 10}}, ["q"], "t.input.q: maxLength None -> 10"),
    ({"q": {"type": "integer"}}, ["q"], "t.input.q: type 'string' -> 'integer'"),
])
def test_input_narrowing_is_breaking(props: dict[str, Any], required: list[str], expected: str) -> None:
    assert expected in _diff(_tool(), _tool(props=props, required=required)).breaking


def test_input_widening_is_not_breaking() -> None:
    old = _tool(props={"q": {"type": "string", "maxLength": 10, "enum": ["a"]}})
    new = _tool(props={"q": {"type": "string", "maxLength": 20, "enum": ["a", "b"]},
                       "page": {"type": "integer"}})
    d = _diff(old, new)
    assert not d.breaking and len(d.changed) == 3


def test_optional_argument_becoming_required_is_breaking() -> None:
    old = _tool(props={"q": {"type": "string"}, "n": {"type": "integer"}})
    new = _tool(props={"q": {"type": "string"}, "n": {"type": "integer"}}, required=["q", "n"])
    assert _diff(old, new).breaking == ["t.input.n: argument is now required"]


def test_output_field_removed_or_optional_is_breaking() -> None:
    gone = _diff(_tool(), _tool(out={"type": "object", "properties": {}, "required": []}))
    optional = _diff(_tool(), _tool(out={"type": "object", "properties": {"total": {"type": "integer"}}}))
    assert gone.breaking == ["t.output.total: output field removed"]
    assert optional.breaking == ["t.output.total: output field is no longer guaranteed"]


def test_output_enum_widening_is_breaking() -> None:
    old = _tool(out={"type": "object", "properties": {"s": {"enum": ["a"]}}})
    new = _tool(out={"type": "object", "properties": {"s": {"enum": ["a", "b"]}}})
    assert _diff(old, new).breaking == ["t.output.s: enum ['a'] -> ['a', 'b']"]


def test_losing_read_only_is_breaking() -> None:
    assert _diff(_tool(), _tool(read_only=False)).breaking == ["t: annotations now allow side effects"]


def test_nested_defs_are_compared() -> None:
    item = {"type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}
    old = _tool(out={"type": "object", "$defs": {"Item": item}, "properties": {}})
    new = _tool(out={"type": "object", "$defs": {"Item": {"type": "object", "properties": {}}}, "properties": {}})
    assert "t.output.$defs.Item.sku: output field removed" in _diff(old, new).breaking


def test_normalise_drops_generated_titles_but_keeps_a_property_named_title() -> None:
    from tests.tool_surface import normalise

    schema = {"title": "Args", "properties": {"title": {"title": "Title", "type": "string"}}}
    assert normalise(schema) == {"properties": {"title": {"type": "string"}}}
