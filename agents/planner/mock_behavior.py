from __future__ import annotations

from typing import Any


def plan_steps(variables: dict[str, Any]) -> dict[str, Any]:
    request = variables["request"]
    return {
        "steps": [
            {"agent": "researcher", "action": "Read the supplier record and screening result."},
            {"agent": "security_coordinator", "action": "Assess policy and risk of the change."},
            {
                "agent": "executor",
                "action": f"Set onboarding status to {request['requested_status']} after approval.",
                "writes": True,
            },
            {"agent": "reviewer", "action": "Independently verify the recorded status."},
        ]
    }
