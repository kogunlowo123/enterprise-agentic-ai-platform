from __future__ import annotations

from typing import Any


def verify(variables: dict[str, Any]) -> dict[str, Any]:
    matches = variables["observed"].get("onboarding_status") == variables["request"]["requested_status"]
    return {
        "verdict": "pass" if matches else "fail",
        "checks": [{"name": "observed_status_matches_request", "passed": matches}],
    }
