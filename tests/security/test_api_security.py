"""Gateway security: authentication, authorization, tenant isolation, input
limits and information disclosure."""

from __future__ import annotations

import base64
import json
import time

import jwt
import pytest

from tests.conftest import AUDIENCE, AUTH_SECRET, ISSUER, PERSONAS, Stack, StackFactory, bearer
from tests.integration.test_workflow import run_to_approval

pytestmark = pytest.mark.postgres

BODY = {
    "workflow_type": "supplier_onboarding_review",
    "input": {
        "supplier_id": "S-1001",
        "requested_status": "approved",
        "justification": "Synthetic security test request.",
    },
}
KEY = {"Idempotency-Key": "security-test-key"}


def claims(**overrides: object) -> dict[str, object]:
    now = int(time.time())
    base: dict[str, object] = {
        "sub": "user-requester",
        "tenant": "acme",
        "roles": ["workflow.submit", "workflow.read"],
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 300,
    }
    base.update(overrides)
    return base


def unsigned(payload: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(payload)}."


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer not-a-jwt",
        "Bearer " + unsigned(claims()),
        "Bearer " + jwt.encode(claims(), "another-secret-of-sufficient-length-000", algorithm="HS256"),
        "Bearer " + jwt.encode(claims(exp=int(time.time()) - 10), AUTH_SECRET, algorithm="HS256"),
        "Bearer " + jwt.encode(claims(aud="another-service"), AUTH_SECRET, algorithm="HS256"),
        "Bearer " + jwt.encode(claims(iss="https://evil.invalid/"), AUTH_SECRET, algorithm="HS256"),
        "Bearer " + jwt.encode({k: v for k, v in claims().items() if k != "tenant"}, AUTH_SECRET, "HS256"),
    ],
    ids=[
        "missing",
        "empty",
        "basic",
        "no-token",
        "garbage",
        "alg-none",
        "wrong-key",
        "expired",
        "wrong-audience",
        "wrong-issuer",
        "no-tenant",
    ],
)
def test_requests_without_a_valid_token_are_rejected(stack: Stack, authorization: str | None) -> None:
    headers = dict(KEY)
    if authorization is not None:
        headers["Authorization"] = authorization
    for method, path in (("POST", "/v1/workflows"), ("GET", "/v1/approvals"), ("GET", "/v1/audit/verify")):
        response = stack.client.request(
            method, path, json=BODY if method == "POST" else None, headers=headers
        )
        assert response.status_code == 401, (method, path, response.text)
        assert response.json()["error"]["code"] == "unauthenticated"
        assert response.headers["www-authenticate"] == "Bearer"


def test_every_versioned_route_requires_authentication(stack: Stack) -> None:
    for route in stack.client.app.routes:  # type: ignore[attr-defined]
        path = getattr(route, "path", "")
        if not path.startswith("/v1/"):
            continue
        for method in getattr(route, "methods", set()) - {"HEAD", "OPTIONS"}:
            url = path.replace("{workflow_id}", "x").replace("{approval_id}", "x")
            assert stack.client.request(method, url).status_code == 401, (method, path)


def test_roles_are_enforced_per_operation(stack: Stack) -> None:
    assert (
        stack.client.post("/v1/workflows", json=BODY, headers={**bearer("reader"), **KEY}).status_code == 403
    )
    assert (
        stack.client.post("/v1/workflows", json=BODY, headers={**bearer("approver"), **KEY}).status_code
        == 403
    )
    assert stack.client.get("/v1/approvals", headers=bearer("requester")).status_code == 403
    # Chain verification spans every tenant, so no tenant role reaches it.
    for persona in ("reader", "requester", "approver", "other-tenant"):
        assert stack.client.get("/v1/audit/verify", headers=bearer(persona)).status_code == 403
    assert stack.client.get("/v1/audit/verify", headers=bearer("operator")).status_code == 200
    workflow_id = stack.submit("S-1001").json()["workflow_id"]
    assert stack.client.get(f"/v1/workflows/{workflow_id}", headers=bearer("reader")).status_code == 200
    assert (
        stack.client.get(f"/v1/workflows/{workflow_id}/events", headers=bearer("reader")).status_code == 403
    )
    stack.drain()


def test_tenant_and_roles_in_the_request_body_or_headers_are_not_trusted(stack: Stack) -> None:
    for injected in (
        {"tenant_id": "globex"},
        {"principal_id": "user-approver"},
        {"roles": ["approval.decide"]},
    ):
        response = stack.client.post(
            "/v1/workflows", json={**BODY, **injected}, headers={**bearer("requester"), **KEY}
        )
        assert response.status_code == 422, response.text
    spoofed = {
        **bearer("requester"),
        "Idempotency-Key": "spoof-header-1",
        "X-Tenant-Id": "globex",
        "X-Roles": "approval.decide",
    }
    created = stack.client.post("/v1/workflows", json=BODY, headers=spoofed)
    assert created.status_code == 202 and created.json()["tenant_id"] == "acme"
    assert stack.client.get("/v1/approvals", headers=spoofed).status_code == 403
    stack.drain()


def test_another_tenant_cannot_see_or_act_on_workflows_and_approvals(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1001")
    outsider = bearer("other-tenant")
    for path in ("", "/events", "/history"):
        response = stack.client.get(f"/v1/workflows/{workflow_id}{path}", headers=outsider)
        assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"
    unknown = stack.client.get("/v1/workflows/00000000-0000-0000-0000-000000000000", headers=outsider)
    assert unknown.json()["error"]["message"] == "workflow not found"  # same answer as a real foreign id

    assert stack.client.get("/v1/approvals", headers=outsider).json() == []
    assert stack.client.get(f"/v1/approvals/{approval['approval_id']}", headers=outsider).status_code == 404
    assert stack.decide(approval, persona="other-tenant").status_code == 404
    assert stack.workflow(workflow_id)["status"] == "awaiting_approval"
    stack.decide(approval, "deny")
    stack.drain()


def test_approval_decision_controls(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1001")
    wrong_digest = stack.client.post(
        f"/v1/approvals/{approval['approval_id']}/decision",
        json={"decision": "approve", "request_digest": "f" * 64, "reason": "approving blind"},
        headers=bearer("approver"),
    )
    assert wrong_digest.status_code == 409
    assert wrong_digest.json()["error"]["code"] == "approval_digest_mismatch"
    assert stack.decide(approval, persona="requester").status_code == 403  # lacks the approver role
    assert stack.decide(approval, persona="reader").status_code == 403
    assert stack.workflow(workflow_id)["status"] == "awaiting_approval"
    stack.decide(approval, "deny")
    stack.drain()


def test_malformed_input_is_rejected_with_the_error_envelope(stack: Stack) -> None:
    headers = {**bearer("requester"), **KEY}
    cases = [
        {**BODY, "workflow_type": "delete_everything"},
        {**BODY, "input": {**BODY["input"], "supplier_id": "S-1001 OR 1=1"}},
        {**BODY, "input": {**BODY["input"], "requested_status": "pending_review"}},
        {**BODY, "input": {**BODY["input"], "justification": "x" * 501}},
        {**BODY, "budget": {"max_steps": 10_000}},
    ]
    for body in cases:
        response = stack.client.post("/v1/workflows", json=body, headers=headers)
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "validation_failed" and error["details"] and error["request_id"]
    missing_key = stack.client.post("/v1/workflows", json=BODY, headers=bearer("requester"))
    assert missing_key.status_code == 422
    bad_json = stack.client.post(
        "/v1/workflows", content=b"{not json", headers={**headers, "Content-Type": "application/json"}
    )
    assert bad_json.status_code == 422


def test_oversized_request_bodies_are_rejected(make_stack: StackFactory) -> None:
    stack = make_stack(max_request_bytes=2048)
    headers = {**bearer("requester"), **KEY, "Content-Type": "application/json"}
    padded = json.dumps({**BODY, "padding": "x" * 5000}).encode()
    response = stack.client.post("/v1/workflows", content=padded, headers=headers)
    assert response.status_code == 413 and response.json()["error"]["code"] == "payload_too_large"

    def chunks():  # type: ignore[no-untyped-def]
        yield padded[:1000]
        yield padded[1000:]

    streamed = stack.client.post("/v1/workflows", content=chunks(), headers=headers)
    assert streamed.status_code == 413


def test_rate_limit_is_enforced_per_principal(make_stack: StackFactory) -> None:
    stack = make_stack(rate_limit_requests=3, rate_limit_window_seconds=60)
    statuses = [stack.client.get("/v1/approvals", headers=bearer("approver")).status_code for _ in range(5)]
    assert statuses == [200, 200, 200, 429, 429]
    limited = stack.client.get("/v1/approvals", headers=bearer("approver"))
    assert limited.json()["error"]["code"] == "rate_limited" and int(limited.headers["retry-after"]) >= 1
    assert stack.client.get("/v1/approvals", headers=bearer("other-tenant")).status_code == 200


def test_errors_do_not_disclose_internals(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("psycopg.OperationalError: password=hunter2 host=postgres")

    monkeypatch.setattr(stack.platform.workflows, "get", explode)
    response = stack.client.get("/v1/workflows/abc", headers=bearer("requester"))
    assert response.status_code == 500
    assert response.json()["error"] == {
        "code": "internal",
        "message": "internal error",
        "request_id": response.headers["x-request-id"],
        "trace_id": response.json()["error"]["trace_id"],
        "details": [],
    }
    assert "hunter2" not in response.text and "psycopg" not in response.text


def test_request_id_is_echoed_only_when_well_formed(stack: Stack) -> None:
    good = stack.client.get("/healthz", headers={"X-Request-ID": "client-req-0001"})
    assert good.headers["x-request-id"] == "client-req-0001"
    for hostile in ("short", "a" * 200, "id with spaces 123", "abc\r\nSet-Cookie: x=1"):
        response = stack.client.get("/v1/approvals", headers={"X-Request-ID": hostile})
        echoed = response.headers["x-request-id"]
        assert echoed != hostile and len(echoed) == 36
        assert response.json()["error"]["request_id"] == echoed
    assert good.headers["x-content-type-options"] == "nosniff"


def test_unknown_routes_and_methods_use_the_error_envelope(stack: Stack) -> None:
    for method, path in (("GET", "/v1/nope"), ("DELETE", "/v1/workflows/abc"), ("GET", "/admin")):
        response = stack.client.request(method, path, headers=bearer("requester"))
        assert response.status_code in (404, 405)
        assert set(response.json()) == {"error"}


def test_persona_fixture_roles_match_expectations() -> None:
    assert "approval.decide" not in PERSONAS["requester"].roles
    assert "workflow.submit" not in PERSONAS["approver"].roles
