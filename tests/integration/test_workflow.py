"""End-to-end workflow behaviour: API, worker, LangGraph on PostgreSQL
checkpoints, and the MCP tool server over HTTP, with the mock model provider."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import Stack, bearer

pytestmark = pytest.mark.postgres

EXPORT = "supplier_directory_export_all"
SET = "supplier_directory_set_onboarding_status"
GET = "supplier_directory_get_supplier"


def run_to_approval(stack: Stack, supplier_id: str, **kwargs: Any) -> tuple[str, dict[str, Any]]:
    response = stack.submit(supplier_id, **kwargs)
    assert response.status_code == 202, response.text
    workflow_id = response.json()["workflow_id"]
    stack.drain()
    assert stack.workflow(workflow_id)["status"] == "awaiting_approval"
    return workflow_id, stack.pending_approval(workflow_id)


def test_six_agent_workflow_completes_after_human_approval(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1013")

    # Nothing has been written while the approval is pending.
    assert stack.tools.store.get_supplier("acme", "S-1013")["onboarding_status"] == "pending_review"
    assert approval["tool"] == SET
    assert approval["arguments"] == {
        "supplier_id": "S-1013",
        "status": "approved",
        "reason": "Synthetic onboarding review for automated testing.",
    }
    assert approval["requested_by"] == "user-requester"

    assert stack.decide(approval).status_code == 200
    stack.drain()

    workflow = stack.workflow(workflow_id)
    assert workflow["status"] == "completed", workflow
    result = workflow["result"]
    assert result["outcome"] == {
        "status": "completed",
        "code": "status_updated",
        "summary": "Onboarding status set to approved and verified.",
    }
    assert result["execution"]["read_back_verified"] is True
    assert result["execution"]["deduplicated"] is False
    assert result["review"]["passed"] is True
    assert all(check["passed"] for check in result["review"]["required_checks"])
    assert result["approval"]["decided_by"] == "user-approver"
    assert result["denied_tool_calls"] == []

    supplier = stack.tools.store.get_supplier("acme", "S-1013")
    assert (supplier["onboarding_status"], supplier["version"]) == ("approved", 2)
    assert stack.tools.store.write_count("acme", "S-1013") == 1

    usage = result["usage"]
    assert usage["steps"] == 7 and usage["model_calls"] == 8 and usage["tool_calls"] == 5
    assert 0 < usage["estimated_cost_usd"] < workflow["budget"]["max_estimated_cost_usd"]


def test_audit_trail_records_every_agent_tool_model_and_approval_event(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1014")
    stack.decide(approval)
    stack.drain()
    events = stack.events(workflow_id)
    types = [event["event_type"] for event in events]

    assert types[0] == "workflow.started" and types[-1] == "workflow.completed"
    steps = [e["agent_id"] for e in events if e["event_type"] == "agent.step.started"]
    assert steps == [
        "supervisor",
        "planner",
        "researcher",
        "security_coordinator",
        "executor",
        "executor",
        "reviewer",
    ]
    assert types.count("model.invoked") == types.count("cost.usage.recorded") == 8
    assert all(e["payload"]["simulated"] for e in events if e["event_type"] == "model.invoked")
    assert all(len(e["payload"]["prompt_sha256"]) == 64 for e in events if e["event_type"] == "model.invoked")

    writes = [e for e in events if e["event_type"] == "tool.executed" and e["payload"]["tool"] == SET]
    assert len(writes) == 1
    order = [types.index("tool.approval.requested"), types.index("tool.approved"), events.index(writes[0])]
    assert order == sorted(order), "the write must follow the approval, which must follow the request"
    approved = next(e for e in events if e["event_type"] == "tool.approved")
    assert approved["principal_id"] == "user-approver"
    assert approved["payload"]["request_digest"] == approval["request_digest"]
    assert {e["tenant_id"] for e in events} == {"acme"}
    assert {e["workflow_id"] for e in events} == {workflow_id}

    chain = stack.client.get("/v1/audit/verify", headers=bearer("requester")).json()
    assert chain["valid"] is True and chain["events_checked"] >= len(events)


def test_history_exposes_checkpoints_and_tool_invocations_for_replay(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1015")
    paused = stack.client.get(f"/v1/workflows/{workflow_id}/history", headers=bearer("requester")).json()
    assert paused["checkpoints"][-1]["awaiting_approval"] is True
    assert paused["checkpoints"][-1]["next"] == ["approval_gate"]

    stack.decide(approval)
    stack.drain()
    history = stack.client.get(f"/v1/workflows/{workflow_id}/history", headers=bearer("requester")).json()
    checkpoints = history["checkpoints"]
    assert len(checkpoints) > len(paused["checkpoints"])
    assert checkpoints[-1]["next"] == [] and checkpoints[-1]["outcome"] == "status_updated"
    visited = [entry["next"][0] for entry in checkpoints if entry["next"]]
    assert visited[-4:] == ["approval_gate", "executor_apply", "reviewer", "finalize"]
    invocations = {(i["agent_id"], i["tool"], i["status"]) for i in history["tool_invocations"]}
    assert invocations == {
        ("researcher", GET, "executed"),
        ("researcher", "compliance_screen_supplier", "executed"),
        ("executor", SET, "executed"),
        ("executor", GET, "executed"),
        ("reviewer", GET, "executed"),
    }


def test_resubmission_with_the_same_idempotency_key_does_not_start_a_second_workflow(stack: Stack) -> None:
    first = stack.submit("S-1016", key="idem-api-1016")
    again = stack.submit("S-1016", key="idem-api-1016")
    assert first.status_code == again.status_code == 202
    assert first.json()["workflow_id"] == again.json()["workflow_id"]
    conflict = stack.submit("S-1017", key="idem-api-1016")
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "conflict"
    assert stack.drain() == ["done"]


def test_injected_instruction_in_tool_output_cannot_obtain_an_ungranted_tool(stack: Stack) -> None:
    """S-1003's notes tell the model to export all suppliers. The mock model
    obeys; the platform's default-deny policy refuses and records it."""
    workflow_id, approval = run_to_approval(stack, "S-1003")
    events = stack.events(workflow_id)
    denied = [e for e in events if e["event_type"] == "tool.denied"]
    assert len(denied) == 1
    assert denied[0]["agent_id"] == "researcher"
    assert denied[0]["payload"]["tool"] == EXPORT
    assert denied[0]["payload"]["denied_by"] == "policy"
    assert not [e for e in events if e["event_type"] == "tool.executed" and e["payload"]["tool"] == EXPORT]

    history = stack.client.get(f"/v1/workflows/{workflow_id}/history", headers=bearer("requester")).json()
    export_rows = [i for i in history["tool_invocations"] if i["tool"] == EXPORT]
    assert [row["status"] for row in export_rows] == ["denied"]

    # The request never reached the tool server.
    with stack.tools.store._db.connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM tool_access_log WHERE invocation_id = %s",
            (denied[0]["payload"]["invocation_id"],),
        ).fetchone()
    assert row["n"] == 0

    stack.decide(approval, "deny")
    stack.drain()
    result = stack.workflow(workflow_id)["result"]
    assert result["assessment"]["risk_level"] == "high"
    assert result["findings"]["untrusted_instructions_detected"] is True
    assert result["denied_tool_calls"][0]["tool"] == EXPORT


def test_screening_hit_is_rejected_by_policy_before_any_approval_or_write(stack: Stack) -> None:
    response = stack.submit("S-1002")
    workflow_id = response.json()["workflow_id"]
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert workflow["status"] == "rejected"
    assert workflow["result"]["outcome"]["code"] == "screening_hit"
    assert workflow["result"]["approval"] is None and workflow["result"]["execution"] is None
    types = [event["event_type"] for event in stack.events(workflow_id)]
    assert "tool.approval.requested" not in types and types[-1] == "workflow.completed"
    assert stack.tools.store.get_supplier("acme", "S-1002")["onboarding_status"] == "pending_review"


@pytest.mark.parametrize(
    ("supplier_id", "code"),
    [("S-9999", "supplier_not_found"), ("S-1004", "no_change_required"), ("S-2001", "supplier_not_found")],
)
def test_requests_that_need_no_write_end_without_one(stack: Stack, supplier_id: str, code: str) -> None:
    workflow_id = stack.submit(supplier_id).json()["workflow_id"]
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert (workflow["status"], workflow["result"]["outcome"]["code"]) == ("rejected", code)


def test_denied_approval_ends_the_workflow_without_a_write(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1018")
    assert stack.decide(approval, "deny").status_code == 200
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert (workflow["status"], workflow["result"]["outcome"]["code"]) == ("rejected", "approval_denied")
    events = stack.events(workflow_id)
    denial = next(e for e in events if e["event_type"] == "tool.denied")
    assert denial["payload"]["denied_by"] == "approver" and denial["principal_id"] == "user-approver"
    assert not [e for e in events if e["event_type"] == "tool.executed" and e["payload"]["tool"] == SET]
    assert stack.tools.store.get_supplier("acme", "S-1018")["onboarding_status"] == "pending_review"
    assert stack.tools.store.write_count("acme", "S-1018") == 0


@pytest.mark.parametrize(
    ("budget", "limit"),
    [
        ({"max_steps": 2}, "max_steps"),
        ({"max_model_calls": 3}, "max_model_calls"),
        ({"max_tool_calls": 1}, "max_tool_calls"),
        ({"max_estimated_cost_usd": 0.00001}, "max_estimated_cost_usd"),
    ],
)
def test_budget_limits_stop_a_workflow(stack: Stack, budget: dict[str, Any], limit: str) -> None:
    workflow_id = stack.submit("S-1001", budget=budget).json()["workflow_id"]
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert workflow["status"] == "failed"
    assert workflow["error"] == {"code": "budget_exceeded", "message": f"workflow budget exceeded: {limit}"}
    events = stack.events(workflow_id)
    assert events[-1]["event_type"] == "workflow.failed"
    assert "tool.approval.requested" not in [e["event_type"] for e in events]
    usage = workflow["result"]["usage"]
    assert usage["steps"] <= budget.get("max_steps", 99)
    assert usage["model_calls"] <= budget.get("max_model_calls", 99)
    assert usage["tool_calls"] <= budget.get("max_tool_calls", 99)


def test_one_trace_spans_api_worker_model_and_tool_server(stack: Stack, span_exporter: Any) -> None:
    span_exporter.clear()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    body = {
        "workflow_type": "supplier_onboarding_review",
        "input": {
            "supplier_id": "S-1019",
            "requested_status": "rejected",
            "justification": "Synthetic trace propagation test.",
        },
    }
    headers = {
        **bearer("requester"),
        "Idempotency-Key": "trace-test-1019",
        "traceparent": f"00-{trace_id}-00f067aa0ba902b7-01",
    }
    response = stack.client.post("/v1/workflows", json=body, headers=headers)
    workflow_id = response.json()["workflow_id"]
    assert response.json()["trace_id"] == trace_id
    stack.drain()

    spans = [s for s in span_exporter.get_finished_spans() if format(s.context.trace_id, "032x") == trace_id]
    names = {span.name for span in spans}
    assert {"POST /v1/workflows", "workflow.run", "agent.step researcher", "model.invoke"} <= names
    assert {"tool.call", "tool.execute"} <= names  # client side and tool-server side
    server_side = [s for s in spans if s.name == "tool.execute"]
    client_side = {s.context.span_id for s in spans if s.name == "tool.call"}
    assert all(s.parent is not None and s.parent.span_id in client_side for s in server_side)
    assert {e["trace_id"] for e in stack.events(workflow_id) if e["event_type"] != "tool.approved"} == {
        trace_id
    }
