"""Researcher: gathers evidence with read-only tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.researcher.mock_behavior import next_action, summarize

MAX_ROUNDS = 3
MAX_REQUESTS_PER_ROUND = 3


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)


class NextAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    done: bool
    tool_requests: list[ToolRequest] = Field(default_factory=list, max_length=MAX_REQUESTS_PER_ROUND)


class Findings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_found: bool
    supplier_name: str | None = None
    current_status: str | None = None
    screening_completed: bool
    screening_hit: bool
    untrusted_instructions_detected: bool
    summary: str = Field(max_length=500)


NEXT_ACTION = AgentDefinition("researcher", "researcher.next_action", "general", NextAction)
SUMMARIZE = AgentDefinition("researcher", "researcher.summarize", "general", Findings)
MOCK_RESPONDERS: dict[str, Any] = {
    "researcher.next_action": next_action,
    "researcher.summarize": summarize,
}
