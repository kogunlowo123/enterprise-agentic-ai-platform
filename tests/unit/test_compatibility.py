from __future__ import annotations

import copy
from typing import Any

import pytest

from enterprise_ai_contracts.compatibility import compare

BASE: dict[str, Any] = {
    "type": "object",
    "required": ["id"],
    "properties": {
        "id": {"type": "string", "maxLength": 64},
        "status": {"enum": ["queued", "running"], "type": "string"},
        "count": {"type": "integer", "minimum": 0},
        "tags": {"type": "array", "items": {"type": "string"}},
        "child": {"$ref": "#/$defs/Child"},
    },
    "$defs": {"Child": {"type": "object", "properties": {"name": {"type": "string"}}}},
}


def changed(mutate: Any) -> dict[str, Any]:
    schema = copy.deepcopy(BASE)
    mutate(schema)
    return schema


def test_identical_schemas_are_compatible() -> None:
    report = compare(BASE, copy.deepcopy(BASE))
    assert report.compatible and not report.additions


BREAKING = {
    "property removed": lambda s: s["properties"].pop("count"),
    "type changed": lambda s: s["properties"]["count"].update(type="string"),
    "became required": lambda s: s["required"].append("status"),
    "enum value removed": lambda s: s["properties"]["status"].update(enum=["queued"]),
    "upper bound tightened": lambda s: s["properties"]["id"].update(maxLength=32),
    "lower bound tightened": lambda s: s["properties"]["count"].update(minimum=1),
    "new bound added": lambda s: s["properties"]["count"].update(maximum=10),
    "definition removed": lambda s: s["$defs"].pop("Child"),
    "nested property removed": lambda s: s["$defs"]["Child"]["properties"].pop("name"),
    "ref retargeted": lambda s: s["properties"]["child"].update({"$ref": "#/$defs/Other"}),
    "array item type changed": lambda s: s["properties"]["tags"]["items"].update(type="integer"),
    "closed to extra properties": lambda s: s.update(additionalProperties=False),
    "open set restricted to enum": lambda s: s["properties"]["id"].update(enum=["a"]),
}


@pytest.mark.parametrize("name", sorted(BREAKING))
def test_breaking_changes_are_detected(name: str) -> None:
    report = compare(BASE, changed(BREAKING[name]))
    assert not report.compatible, name


def test_additions_are_compatible_and_reported() -> None:
    def mutate(schema: dict[str, Any]) -> None:
        schema["properties"]["note"] = {"type": "string"}
        schema["properties"]["status"]["enum"].append("done")
        schema["properties"]["id"]["maxLength"] = 128

    report = compare(BASE, changed(mutate))
    assert report.compatible
    assert len(report.additions) == 2
