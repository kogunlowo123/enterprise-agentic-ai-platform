from __future__ import annotations

from typing import Any

from agents.toolkit import SET_ONBOARDING_STATUS


def propose(variables: dict[str, Any]) -> dict[str, Any]:
    request = variables["request"]
    return {
        "tool": SET_ONBOARDING_STATUS,
        "arguments": {
            "supplier_id": request["supplier_id"],
            "status": request["requested_status"],
            "reason": request["justification"],
        },
    }
