"""Supervisor: classifies the request and selects the lowest-complexity path."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.supervisor.mock_behavior import route_request


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supported: bool
    path: Literal["agentic_workflow", "unsupported"]
    requires_write: bool
    objective: str = Field(max_length=300)


AGENT = AgentDefinition("supervisor", "supervisor.route", "small", RouteDecision)
MOCK_RESPONDERS: dict[str, Any] = {"supervisor.route": route_request}
