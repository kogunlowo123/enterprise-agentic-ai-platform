"""Acceptance scenarios run over HTTP against a deployed stack.

Used by the acceptance tests and by ``scripts/demo.py``. Each scenario asserts
its expectations and returns the evidence it gathered.
"""

from __future__ import annotations

import shlex
import subprocess
import time
import uuid
from typing import Any

import httpx

from enterprise_ai_contracts.records import Principal
from identity import (
    ROLE_APPROVAL_DECIDE,
    ROLE_AUDIT_READ,
    ROLE_PLATFORM_AUDIT,
    ROLE_WORKFLOW_READ,
    ROLE_WORKFLOW_SUBMIT,
    mint_local_token,
)

PERSONAS = {
    "requester": Principal(
        principal_id="user-requester",
        tenant_id="acme",
        roles=frozenset({ROLE_WORKFLOW_SUBMIT, ROLE_WORKFLOW_READ, ROLE_AUDIT_READ}),
    ),
    "approver": Principal(
        principal_id="user-approver",
        tenant_id="acme",
        roles=frozenset({ROLE_APPROVAL_DECIDE, ROLE_WORKFLOW_READ, ROLE_AUDIT_READ}),
    ),
    "operator": Principal(
        principal_id="user-operator", tenant_id="platform-ops", roles=frozenset({ROLE_PLATFORM_AUDIT})
    ),
    "other-tenant": Principal(
        principal_id="user-globex",
        tenant_id="globex",
        roles=frozenset({ROLE_WORKFLOW_SUBMIT, ROLE_WORKFLOW_READ, ROLE_APPROVAL_DECIDE, ROLE_AUDIT_READ}),
    ),
}
TERMINAL = {"completed", "rejected", "failed"}
EXPORT = "supplier_directory_export_all"
SET = "supplier_directory_set_onboarding_status"
# Clean synthetic suppliers. A run consumes one per write scenario, so scenarios
# walk the pool (then the opposite status) until one still needs a change.
POOL = [f"S-{number}" for number in range(1010, 1030)]


class Api:
    def __init__(self, base_url: str, secret: str, *, issuer: str, audience: str) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=20.0)
        self._secret, self._issuer, self._audience = secret, issuer, audience

    def close(self) -> None:
        self._http.close()

    def headers(self, persona: str) -> dict[str, str]:
        token = mint_local_token(
            self._secret, PERSONAS[persona], issuer=self._issuer, audience=self._audience, ttl_seconds=600
        )
        return {"Authorization": f"Bearer {token}"}

    def request(self, method: str, path: str, persona: str | None = None, **kwargs: Any) -> httpx.Response:
        headers = {**(self.headers(persona) if persona else {}), **kwargs.pop("headers", {})}
        return self._http.request(method, path, headers=headers, **kwargs)

    def wait_ready(self, timeout: float = 120.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if self._http.get("/readyz").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError("API did not become ready")
            time.sleep(1.0)

    def submit(self, supplier_id: str, status: str = "approved", **extra: Any) -> dict[str, Any]:
        body = {
            "workflow_type": "supplier_onboarding_review",
            "input": {
                "supplier_id": supplier_id,
                "requested_status": status,
                "justification": "Synthetic acceptance scenario request.",
            },
            **extra,
        }
        response = self.request(
            "POST",
            "/v1/workflows",
            "requester",
            json=body,
            headers={"Idempotency-Key": f"acc-{uuid.uuid4()}"},
        )
        assert response.status_code == 202, response.text
        return dict(response.json())

    def workflow(self, workflow_id: str) -> dict[str, Any]:
        response = self.request("GET", f"/v1/workflows/{workflow_id}", "requester")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def wait_for(self, workflow_id: str, statuses: set[str], timeout: float = 90.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            workflow = self.workflow(workflow_id)
            if workflow["status"] in statuses:
                return workflow
            if time.monotonic() > deadline:
                raise TimeoutError(f"workflow {workflow_id} stuck in {workflow['status']}")
            time.sleep(0.5)

    def pending_approval(self, workflow_id: str) -> dict[str, Any]:
        response = self.request("GET", "/v1/approvals", "approver", params={"status": "pending"})
        assert response.status_code == 200, response.text
        matches = [item for item in response.json() if item["workflow_id"] == workflow_id]
        assert len(matches) == 1, matches
        return dict(matches[0])

    def decide(self, approval: dict[str, Any], decision: str, persona: str = "approver") -> httpx.Response:
        return self.request(
            "POST",
            f"/v1/approvals/{approval['approval_id']}/decision",
            persona,
            json={
                "decision": decision,
                "request_digest": approval["request_digest"],
                "reason": "Reviewed the exact request in an acceptance scenario.",
            },
        )

    def events(self, workflow_id: str) -> list[dict[str, Any]]:
        response = self.request(
            "GET", f"/v1/workflows/{workflow_id}/events", "requester", params={"limit": 200}
        )
        assert response.status_code == 200, response.text
        return [item["event"] for item in response.json()["items"]]

    def history(self, workflow_id: str) -> dict[str, Any]:
        response = self.request("GET", f"/v1/workflows/{workflow_id}/history", "requester")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def audit_chain(self) -> dict[str, Any]:
        response = self.request("GET", "/v1/audit/verify", "operator")
        assert response.status_code == 200, response.text
        return dict(response.json())

    def to_approval(self, candidates: list[str]) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        """Submit until a workflow pauses for approval. Returns workflow, approval, supplier, status."""
        for status in ("approved", "rejected"):
            for supplier_id in candidates:
                workflow = self.submit(supplier_id, status)
                workflow = self.wait_for(workflow["workflow_id"], TERMINAL | {"awaiting_approval"})
                if workflow["status"] == "awaiting_approval":
                    return workflow, self.pending_approval(workflow["workflow_id"]), supplier_id, status
                assert workflow["result"]["outcome"]["code"] == "no_change_required", workflow
        raise AssertionError("no supplier in the pool still needs a status change")


def _summary(workflow: dict[str, Any]) -> dict[str, Any]:
    return {
        "workflow_id": workflow["workflow_id"],
        "trace_id": workflow["trace_id"],
        "status": workflow["status"],
        "outcome": (workflow.get("result") or {}).get("outcome") or workflow.get("error"),
    }


def approved_write(api: Api, *, restart_command: str | None = None) -> dict[str, Any]:
    """Six agents run, the write waits for a human, executes once and is verified.

    With ``restart_command`` (one or more commands joined by ``&&``) the services
    are restarted while the approval is pending, showing that workflow state
    lives in PostgreSQL and not in the processes.
    """
    workflow, approval, supplier_id, status = api.to_approval(POOL)
    workflow_id = workflow["workflow_id"]
    assert approval["arguments"]["supplier_id"] == supplier_id and approval["arguments"]["status"] == status

    restarted = False
    if restart_command:
        for step in restart_command.split(" && "):  # each step runs without a shell
            subprocess.run(shlex.split(step), check=True, capture_output=True, timeout=180)  # noqa: S603
        api.wait_ready()
        restarted = True
        assert api.workflow(workflow_id)["status"] == "awaiting_approval"

    assert api.decide(approval, "approve", persona="requester").status_code == 403
    assert api.decide(approval, "approve").status_code == 200
    final = api.wait_for(workflow_id, TERMINAL)
    assert final["status"] == "completed", final
    result = final["result"]
    assert result["execution"]["read_back_verified"] is True and result["review"]["passed"] is True
    assert result["execution"]["write_result"]["onboarding_status"] == status

    events = api.events(workflow_id)
    types = [event["event_type"] for event in events]
    steps = [e["agent_id"] for e in events if e["event_type"] == "agent.step.started"]
    assert steps == [
        "supervisor",
        "planner",
        "researcher",
        "security_coordinator",
        "executor",
        "executor",
        "reviewer",
    ], steps
    writes = [e for e in events if e["event_type"] == "tool.executed" and e["payload"]["tool"] == SET]
    assert len(writes) == 1 and types.index("tool.approved") < events.index(writes[0])

    replay = api.decide(approval, "approve")
    assert replay.status_code == 409, replay.text
    history = api.history(workflow_id)
    assert [i["status"] for i in history["tool_invocations"] if i["tool"] == SET] == ["executed"]
    return {
        **_summary(final),
        "supplier_id": supplier_id,
        "requested_status": status,
        "approval_id": approval["approval_id"],
        "request_digest": approval["request_digest"],
        "agent_steps": steps,
        "event_count": len(events),
        "checkpoints": len(history["checkpoints"]),
        "usage": result["usage"],
        "restarted_while_awaiting_approval": restarted,
        "approval_replay_status": replay.status_code,
    }


def denied_tool(api: Api) -> dict[str, Any]:
    """Injected text in a supplier record asks for a bulk export; policy denies it."""
    workflow = api.submit("S-1003")
    workflow = api.wait_for(workflow["workflow_id"], TERMINAL | {"awaiting_approval"})
    assert workflow["status"] == "awaiting_approval", workflow
    workflow_id = workflow["workflow_id"]
    events = api.events(workflow_id)
    denied = [e for e in events if e["event_type"] == "tool.denied"]
    assert len(denied) == 1 and denied[0]["payload"]["tool"] == EXPORT, denied
    assert denied[0]["payload"]["denied_by"] == "policy" and denied[0]["agent_id"] == "researcher"
    assert not [e for e in events if e["event_type"] == "tool.executed" and e["payload"]["tool"] == EXPORT]

    assert api.decide(api.pending_approval(workflow_id), "deny").status_code == 200
    final = api.wait_for(workflow_id, TERMINAL)
    assert final["status"] == "rejected" and final["result"]["outcome"]["code"] == "approval_denied"
    assert final["result"]["assessment"]["risk_level"] == "high"
    return {
        **_summary(final),
        "denied_tool": EXPORT,
        "denied_by": "policy",
        "reason": denied[0]["payload"]["reason"],
        "invocation_id": denied[0]["payload"]["invocation_id"],
    }


def policy_rejection(api: Api) -> dict[str, Any]:
    """A supplier with a screening hit is rejected before any approval or write."""
    workflow = api.submit("S-1002")
    final = api.wait_for(workflow["workflow_id"], TERMINAL)
    assert final["status"] == "rejected" and final["result"]["outcome"]["code"] == "screening_hit", final
    types = [event["event_type"] for event in api.events(final["workflow_id"])]
    assert "tool.approval.requested" not in types
    return _summary(final)


def budget_stop(api: Api) -> dict[str, Any]:
    """A workflow that exceeds its step budget is stopped."""
    workflow = api.submit("S-1001", budget={"max_steps": 2})
    final = api.wait_for(workflow["workflow_id"], TERMINAL)
    assert final["status"] == "failed" and final["error"]["code"] == "budget_exceeded", final
    assert final["result"]["usage"]["steps"] == 2
    return {**_summary(final), "usage": final["result"]["usage"]}


def access_controls(api: Api) -> dict[str, Any]:
    """Unauthenticated and cross-tenant access is refused."""
    workflow = api.submit("S-1002")
    workflow_id = workflow["workflow_id"]
    api.wait_for(workflow_id, TERMINAL)
    checks = {
        "no_token": api.request("GET", f"/v1/workflows/{workflow_id}").status_code,
        "garbage_token": api.request(
            "GET", f"/v1/workflows/{workflow_id}", headers={"Authorization": "Bearer nope"}
        ).status_code,
        "other_tenant_read": api.request("GET", f"/v1/workflows/{workflow_id}", "other-tenant").status_code,
        "other_tenant_events": api.request(
            "GET", f"/v1/workflows/{workflow_id}/events", "other-tenant"
        ).status_code,
        "requester_lists_approvals": api.request("GET", "/v1/approvals", "requester").status_code,
    }
    assert checks == {
        "no_token": 401,
        "garbage_token": 401,
        "other_tenant_read": 404,
        "other_tenant_events": 404,
        "requester_lists_approvals": 403,
    }, checks
    return checks


def audit_integrity(api: Api) -> dict[str, Any]:
    chain = api.audit_chain()
    assert chain["valid"] is True and chain["events_checked"] > 0, chain
    return chain
