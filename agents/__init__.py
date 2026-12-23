"""The six agents of the supplier onboarding review workflow.

Each agent package holds a definition (identity, pinned prompt, model alias,
output schema) and a ``mock_behavior`` module: the deterministic responder the
offline mock provider runs in place of a model for that agent's prompts.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agents import executor, planner, researcher, reviewer, security_coordinator, supervisor

AGENT_IDS = ("supervisor", "planner", "researcher", "security_coordinator", "executor", "reviewer")


def mock_responders() -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """Prompt id -> deterministic responder, for the mock provider."""
    responders: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
    for module in (supervisor, planner, researcher, security_coordinator, executor, reviewer):
        responders.update(module.MOCK_RESPONDERS)
    return responders
