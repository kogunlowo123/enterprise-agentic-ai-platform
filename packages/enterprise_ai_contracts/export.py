"""Generate the committed JSON Schema files from the contract models.

Usage::

    python -m enterprise_ai_contracts.export            # rewrite schemas/v1
    python -m enterprise_ai_contracts.export --check    # fail if committed files drift
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from enterprise_ai_contracts import CONTRACT_MAJOR, CONTRACT_VERSION, errors, events, records

SCHEMA_ROOT = Path(__file__).parent / "schemas" / CONTRACT_MAJOR
SCHEMA_ID_BASE = "https://schemas.enterprise-ai.example/contracts"

RECORD_MODELS: tuple[type[BaseModel], ...] = (
    records.Principal,
    records.WorkflowBudget,
    records.BudgetUsage,
    records.WorkflowSubmission,
    records.WorkflowRecord,
    records.ToolInvocationRecord,
    records.ToolGrantClaims,
    records.ApprovalRecord,
    records.ApprovalDecisionRequest,
    records.ModelRequest,
    records.ModelResponse,
    records.PageInfo,
)


def _snake(name: str) -> str:
    out = []
    for index, char in enumerate(name):
        if char.isupper() and index:
            out.append("_")
        out.append(char.lower())
    return "".join(out)


def build_schemas() -> dict[str, dict[str, Any]]:
    """Return ``relative path -> schema`` for every published contract."""
    schemas: dict[str, dict[str, Any]] = {}

    def add(path: str, model: type[BaseModel]) -> None:
        schema = model.model_json_schema(mode="serialization")
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"{SCHEMA_ID_BASE}/{CONTRACT_MAJOR}/{path}"
        schema["x-contract-version"] = CONTRACT_VERSION
        schemas[path] = schema

    for model in RECORD_MODELS:
        add(f"records/{_snake(model.__name__)}.schema.json", model)
    add("errors/error_envelope.schema.json", errors.ErrorEnvelope)
    add("events/event_envelope.schema.json", events.EventEnvelope)
    for event_type, payload in events.PAYLOAD_MODELS.items():
        add(f"events/payloads/{event_type.value}.schema.json", payload)
    return schemas


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def write_schemas(root: Path) -> list[Path]:
    written = []
    for relative, schema in build_schemas().items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render(schema), encoding="utf-8", newline="\n")
        written.append(target)
    return written


def find_drift(root: Path) -> list[str]:
    """Names of committed schema files that differ from the models."""
    expected = build_schemas()
    problems = []
    for relative, schema in expected.items():
        target = root / relative
        if not target.exists():
            problems.append(f"missing: {relative}")
        elif target.read_text(encoding="utf-8") != render(schema):
            problems.append(f"out of date: {relative}")
    committed = {p.relative_to(root).as_posix() for p in root.rglob("*.schema.json")}
    problems.extend(f"orphaned: {name}" for name in sorted(committed - set(expected)))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=SCHEMA_ROOT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = find_drift(args.out)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    for path in write_schemas(args.out):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
