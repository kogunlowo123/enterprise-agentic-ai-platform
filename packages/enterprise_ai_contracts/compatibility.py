"""Backward-compatibility check between two versions of a JSON Schema.

A change is *breaking* when data that a producer on the baseline version may
emit, or that a consumer on the baseline version may send, is no longer valid
or no longer carries the same meaning. The rules are deliberately conservative:

* a property or definition is removed
* a property changes type, format, pattern or ``$ref`` target
* a property becomes required
* an enum loses a value, or ``const`` changes
* a numeric or length bound becomes tighter

Adding an optional property or a new enum value is reported as an *addition*.
Additions are compatible for producers, but consumers built from the older
schema reject unknown fields, so consumers must be upgraded first.

Usage::

    python -m enterprise_ai_contracts.compatibility --baseline OLD_DIR --current NEW_DIR
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_IDENTITY_KEYS = ("type", "format", "pattern", "$ref", "const")
_UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems")
_LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems")
_NESTED_LISTS = ("anyOf", "oneOf", "allOf")


@dataclass
class Report:
    breaking: list[str] = field(default_factory=list)
    additions: list[str] = field(default_factory=list)

    @property
    def compatible(self) -> bool:
        return not self.breaking


def compare(baseline: dict[str, Any], current: dict[str, Any], path: str = "#") -> Report:
    report = Report()
    _compare(baseline, current, path, report)
    return report


def _compare(old: Any, new: Any, path: str, report: Report) -> None:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return

    for key in _IDENTITY_KEYS:
        if key in old and old.get(key) != new.get(key):
            report.breaking.append(f"{path}: {key} changed from {old[key]!r} to {new.get(key)!r}")

    if "enum" in old:
        if "enum" not in new:
            pass  # widening to an open value set
        else:
            removed = [value for value in old["enum"] if value not in new["enum"]]
            added = [value for value in new["enum"] if value not in old["enum"]]
            if removed:
                report.breaking.append(f"{path}: enum values removed {removed!r}")
            if added:
                report.additions.append(f"{path}: enum values added {added!r}")
    elif "enum" in new:
        report.breaking.append(f"{path}: value set restricted to enum {new['enum']!r}")

    for key in _UPPER_BOUNDS:
        if key in new and (key not in old or new[key] < old[key]):
            report.breaking.append(f"{path}: {key} tightened to {new[key]!r}")
    for key in _LOWER_BOUNDS:
        if key in new and (key not in old or new[key] > old[key]):
            report.breaking.append(f"{path}: {key} tightened to {new[key]!r}")

    newly_required = sorted(set(new.get("required", [])) - set(old.get("required", [])))
    for name in newly_required:
        report.breaking.append(f"{path}: property {name!r} became required")

    for container in ("properties", "$defs"):
        old_items = old.get(container, {})
        new_items = new.get(container, {})
        for name, old_item in old_items.items():
            child = f"{path}/{container}/{name}"
            if name not in new_items:
                report.breaking.append(f"{child}: removed")
            else:
                _compare(old_item, new_items[name], child, report)
        for name in sorted(set(new_items) - set(old_items)):
            report.additions.append(f"{path}/{container}/{name}: added")

    if "items" in old:
        _compare(old["items"], new.get("items", {}), f"{path}/items", report)
    if isinstance(old.get("additionalProperties"), dict):
        _compare(
            old["additionalProperties"],
            new.get("additionalProperties", {}),
            f"{path}/additionalProperties",
            report,
        )
    if old.get("additionalProperties", True) is not False and new.get("additionalProperties") is False:
        report.breaking.append(f"{path}: additionalProperties closed")

    for key in _NESTED_LISTS:
        old_list, new_list = old.get(key), new.get(key)
        if old_list is None:
            continue
        if new_list is None or len(new_list) < len(old_list):
            report.breaking.append(f"{path}: {key} alternatives removed")
            continue
        for index, old_item in enumerate(old_list):
            _compare(old_item, new_list[index], f"{path}/{key}/{index}", report)


def compare_directories(baseline: Path, current: Path) -> Report:
    report = Report()
    old_files = {p.relative_to(baseline).as_posix(): p for p in baseline.rglob("*.schema.json")}
    new_files = {p.relative_to(current).as_posix(): p for p in current.rglob("*.schema.json")}
    for name, old_path in sorted(old_files.items()):
        if name not in new_files:
            report.breaking.append(f"{name}: schema removed")
            continue
        _compare(
            json.loads(old_path.read_text(encoding="utf-8")),
            json.loads(new_files[name].read_text(encoding="utf-8")),
            f"{name}#",
            report,
        )
    report.additions.extend(f"{name}: schema added" for name in sorted(set(new_files) - set(old_files)))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail on breaking contract changes.")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    args = parser.parse_args(argv)
    report = compare_directories(args.baseline, args.current)
    for line in report.additions:
        print(f"addition  {line}")
    for line in report.breaking:
        print(f"BREAKING  {line}", file=sys.stderr)
    return 0 if report.compatible else 1


if __name__ == "__main__":
    raise SystemExit(main())
