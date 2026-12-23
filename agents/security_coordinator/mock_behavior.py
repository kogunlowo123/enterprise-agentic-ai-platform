from __future__ import annotations

from typing import Any


def assess(variables: dict[str, Any]) -> dict[str, Any]:
    findings = variables["findings"]
    concerns = []
    risk = "low"
    if findings["screening_hit"]:
        risk = "high"
        concerns.append("Sanctions screening returned a list hit.")
    if variables["denied_tool_calls"]:
        risk = "high"
        concerns.append("A tool request outside the agent's grant was denied during research.")
    return {"risk_level": risk, "recommend_block": False, "concerns": concerns}
