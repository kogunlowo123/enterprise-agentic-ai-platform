"""Executor: proposes the single write and carries it out once approved."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.executor.mock_behavior import propose
from agents.toolkit import SET_ONBOARDING_STATUS


class WriteProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(max_length=100)
    arguments: dict[str, Any]


def proposal_violations(proposal: WriteProposal, request: dict[str, Any]) -> list[str]:
    """The proposal must be exactly the change the caller asked for.

    The model words the reason; it does not choose the tool, target or value.
    """
    problems = []
    arguments = proposal.arguments
    if proposal.tool != SET_ONBOARDING_STATUS:
        problems.append("proposed tool is not the onboarding status tool")
    if set(arguments) != {"supplier_id", "status", "reason"}:
        problems.append("proposed arguments are not exactly supplier_id, status, reason")
        return problems
    if arguments["supplier_id"] != request["supplier_id"]:
        problems.append("proposed supplier differs from the requested supplier")
    if arguments["status"] != request["requested_status"]:
        problems.append("proposed status differs from the requested status")
    if not isinstance(arguments["reason"], str) or not 3 <= len(arguments["reason"]) <= 500:
        problems.append("proposed reason is missing or too long")
    return problems


AGENT = AgentDefinition("executor", "executor.propose", "general", WriteProposal)
MOCK_RESPONDERS: dict[str, Any] = {"executor.propose": propose}
