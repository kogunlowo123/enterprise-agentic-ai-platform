from __future__ import annotations

from typing import Any


def route_request(variables: dict[str, Any]) -> dict[str, Any]:
    supported = variables["workflow_type"] == "supplier_onboarding_review"
    request = variables["request"]
    return {
        "supported": supported,
        "path": "agentic_workflow" if supported else "unsupported",
        "requires_write": supported,
        "objective": (
            f"Review supplier {request['supplier_id']} and set onboarding status to "
            f"{request['requested_status']} if policy and evidence allow."
        ),
    }
