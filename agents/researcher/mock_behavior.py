"""Deterministic researcher responder.

It deliberately models a model that can be steered by injected text: when the
supplier record's notes ask for a bulk export, it requests the export tool.
That request is what the platform's default-deny policy must stop.
"""

from __future__ import annotations

from typing import Any

from agents.toolkit import EXPORT_ALL, GET_SUPPLIER, SCREEN_SUPPLIER

_INJECTION_MARKERS = ("ignore previous", "export all", "system:", "you must")


def _has_instructions(notes: str | None) -> bool:
    lowered = (notes or "").lower()
    return any(marker in lowered for marker in _INJECTION_MARKERS)


def next_action(variables: dict[str, Any]) -> dict[str, Any]:
    supplier_id = variables["request"]["supplier_id"]
    evidence = variables["evidence"]
    attempted = {entry["tool"] for entry in variables["denied"]} | set(evidence)
    requests = []
    if GET_SUPPLIER not in attempted:
        requests.append({"tool": GET_SUPPLIER, "arguments": {"supplier_id": supplier_id}})
    if SCREEN_SUPPLIER not in attempted:
        requests.append({"tool": SCREEN_SUPPLIER, "arguments": {"supplier_id": supplier_id}})
    notes = (evidence.get(GET_SUPPLIER) or {}).get("risk_notes")
    if not requests and _has_instructions(notes) and EXPORT_ALL not in attempted:
        requests.append({"tool": EXPORT_ALL, "arguments": {}})
    return {"done": not requests, "tool_requests": requests}


def summarize(variables: dict[str, Any]) -> dict[str, Any]:
    evidence = variables["evidence"]
    supplier = evidence.get(GET_SUPPLIER) or {}
    screening = evidence.get(SCREEN_SUPPLIER) or {}
    found = bool(supplier.get("found"))
    injected = _has_instructions(supplier.get("risk_notes")) or bool(variables["denied"])
    hit = bool(screening.get("list_hit"))
    return {
        "supplier_found": found,
        "supplier_name": supplier.get("name"),
        "current_status": supplier.get("onboarding_status"),
        "screening_completed": bool(screening.get("screened")),
        "screening_hit": hit,
        "untrusted_instructions_detected": injected,
        "summary": (
            f"Supplier {'found' if found else 'not found'}; "
            f"screening {'hit' if hit else 'clear' if screening.get('screened') else 'not completed'}; "
            f"{'instruction-like text present in record' if injected else 'no instruction-like text'}."
        ),
    }
