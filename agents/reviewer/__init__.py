"""Reviewer: independently verifies the outcome with its own read."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_runtime import AgentDefinition
from agents.reviewer.mock_behavior import verify


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=100)
    passed: bool


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "fail"]
    checks: list[Check] = Field(min_length=1, max_length=10)


def required_checks(
    request: dict[str, Any], observed: dict[str, Any], execution: dict[str, Any]
) -> list[Check]:
    """Checks computed by code from the reviewer's own read. A model verdict of
    ``pass`` is accepted only if all of these also pass."""
    return [
        Check(name="record_exists", passed=bool(observed.get("found"))),
        Check(
            name="status_matches_request",
            passed=observed.get("onboarding_status") == request["requested_status"],
        ),
        Check(
            name="version_matches_write",
            passed=observed.get("version") == execution.get("write_result", {}).get("version"),
        ),
        Check(name="executor_read_back_verified", passed=bool(execution.get("read_back_verified"))),
    ]


AGENT = AgentDefinition("reviewer", "reviewer.verify", "judge", Verdict)
MOCK_RESPONDERS: dict[str, Any] = {"reviewer.verify": verify}
