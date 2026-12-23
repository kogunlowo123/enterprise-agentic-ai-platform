"""Planner: proposes the ordered steps for the objective."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.planner.mock_behavior import plan_steps

StepAgent = Literal["researcher", "security_coordinator", "executor", "reviewer"]


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: StepAgent
    action: str = Field(max_length=200)
    writes: bool = False


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[PlanStep] = Field(min_length=1, max_length=8)


def plan_violations(plan: Plan) -> list[str]:
    """Structural rules a plan must satisfy regardless of what the model wrote."""
    order = [step.agent for step in plan.steps]
    problems = []
    for position, step in enumerate(plan.steps):
        if step.writes and step.agent != "executor":
            problems.append(f"step {position + 1}: only the executor may write")
        if step.writes and "security_coordinator" not in order[:position]:
            problems.append(f"step {position + 1}: write is not preceded by a security assessment")
        if step.writes and "reviewer" not in order[position + 1 :]:
            problems.append(f"step {position + 1}: write is not followed by an independent review")
    if "researcher" not in order:
        problems.append("plan gathers no evidence")
    return problems


AGENT = AgentDefinition("planner", "planner.plan", "general", Plan)
MOCK_RESPONDERS: dict[str, Any] = {"planner.plan": plan_steps}
