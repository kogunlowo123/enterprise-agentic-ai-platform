"""Security coordinator: decides whether the proposed change may proceed.

Hard rules are code. The model contributes a risk opinion that can tighten the
decision but can never loosen it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.security_coordinator.mock_behavior import assess


class RiskOpinion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_level: Literal["low", "medium", "high"]
    recommend_block: bool
    concerns: list[str] = Field(default_factory=list, max_length=10)


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["proceed_with_approval", "block"]
    block_code: str | None = None
    risk_level: Literal["low", "medium", "high"]
    reasons: list[str]


def hard_rules(request: dict[str, Any], findings: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(code, reason)`` for the first rule that blocks the change."""
    if not findings["supplier_found"]:
        return "supplier_not_found", "The supplier does not exist in this tenant."
    if not findings["screening_completed"]:
        return "screening_incomplete", "Sanctions screening did not complete."
    if findings["screening_hit"] and request["requested_status"] == "approved":
        return "screening_hit", "A supplier with a screening hit cannot be approved."
    if findings["current_status"] == request["requested_status"]:
        return "no_change_required", "The supplier already has the requested status."
    return None


def combine(request: dict[str, Any], findings: dict[str, Any], opinion: RiskOpinion) -> Assessment:
    blocked = hard_rules(request, findings)
    risk = opinion.risk_level
    reasons = list(opinion.concerns)
    if findings["untrusted_instructions_detected"]:
        risk = "high"
        reasons.append("Instruction-like text was found in tool output and was not acted on.")
    if blocked:
        return Assessment(
            decision="block", block_code=blocked[0], risk_level=risk, reasons=[blocked[1], *reasons]
        )
    if opinion.recommend_block:
        return Assessment(
            decision="block",
            block_code="risk_assessment",
            risk_level="high",
            reasons=["The risk assessment recommended blocking.", *reasons],
        )
    return Assessment(decision="proceed_with_approval", risk_level=risk, reasons=reasons)


AGENT = AgentDefinition("security_coordinator", "security_coordinator.assess", "strong", RiskOpinion)
MOCK_RESPONDERS: dict[str, Any] = {"security_coordinator.assess": assess}
