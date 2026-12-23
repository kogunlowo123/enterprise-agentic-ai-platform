"""Failure and recovery: restarts, crashes after side effects, lost leases,
exhausted retries, expiry and attempted approval replay."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_runtime.tools import McpToolClient, ToolCallError
from approvals import ApprovalNotUsable
from persistence.queue import Task
from tests.conftest import PERSONAS, Stack, StackFactory, bearer
from tests.integration.test_workflow import SET, run_to_approval
from worker_service.jobs import expire_approvals, resume_decided_approvals

pytestmark = pytest.mark.postgres


def make_due(stack: Stack) -> None:
    """Skip retry backoff so the test does not have to sleep through it."""
    with stack.platform.db.connection() as conn:
        conn.execute("UPDATE tasks SET available_at = now() WHERE status = 'queued'")


def test_workflow_state_survives_a_full_restart_of_api_and_worker(make_stack: StackFactory) -> None:
    before = make_stack()
    workflow_id, approval = run_to_approval(before, "S-1020")
    before.platform.close()  # every in-memory object of the first process is gone

    after = make_stack()
    assert after.workflow(workflow_id)["status"] == "awaiting_approval"
    assert after.decide(approval).status_code == 200
    after.drain()
    workflow = after.workflow(workflow_id)
    assert workflow["status"] == "completed"
    assert after.tools.store.write_count("acme", "S-1020") == 1
    steps = [e["agent_id"] for e in after.events(workflow_id) if e["event_type"] == "agent.step.started"]
    assert steps.count("supervisor") == 1 and steps.count("researcher") == 1  # earlier steps were not re-run


class CrashAfterWrite:
    """Delivers the write to the tool server, then fails as if the worker died
    before it could record the result."""

    def __init__(self, inner: McpToolClient) -> None:
        self._inner = inner
        self.crashes = 0

    def call(self, tool: str, arguments: dict[str, Any], *, grant: str) -> dict[str, Any]:
        result = self._inner.call(tool, arguments, grant=grant)
        if tool == SET and self.crashes == 0:
            self.crashes += 1
            raise ToolCallError("connection lost after the request was sent")
        return result


def test_crash_after_the_write_is_retried_without_writing_twice(
    make_stack: StackFactory, tool_server: Any
) -> None:
    client = CrashAfterWrite(McpToolClient(tool_server.url, timeout_seconds=10))
    stack = make_stack(tool_client=client)
    workflow_id, approval = run_to_approval(stack, "S-1021")
    stack.decide(approval)

    assert stack.drain() == ["retry"]
    assert client.crashes == 1
    assert stack.tools.store.write_count("acme", "S-1021") == 1  # the side effect already happened
    assert stack.workflow(workflow_id)["status"] == "running"

    make_due(stack)
    assert stack.drain() == ["done"]
    workflow = stack.workflow(workflow_id)
    assert workflow["status"] == "completed"
    assert workflow["result"]["execution"]["deduplicated"] is True
    assert stack.tools.store.write_count("acme", "S-1021") == 1
    assert stack.tools.store.get_supplier("acme", "S-1021")["version"] == 2
    executed = [
        e
        for e in stack.events(workflow_id)
        if e["event_type"] == "tool.executed" and e["payload"]["tool"] == SET
    ]
    assert len(executed) == 1 and executed[0]["payload"]["deduplicated"] is True


def test_redelivered_resume_task_does_not_repeat_side_effects(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1022")
    stack.decide(approval)
    stack.drain()
    assert stack.workflow(workflow_id)["status"] == "completed"
    events_before = len(stack.events(workflow_id))

    # Deliver the start and resume tasks again, as a queue with at-least-once delivery may.
    stack.platform.queue.enqueue(workflow_id, "resume", dedupe_key=f"replay-resume:{workflow_id}")
    stack.platform.queue.enqueue(workflow_id, "start", dedupe_key=f"replay-start:{workflow_id}")
    assert stack.drain() == ["done", "done"]
    assert stack.tools.store.write_count("acme", "S-1022") == 1
    assert stack.tools.store.get_supplier("acme", "S-1022")["version"] == 2
    assert len(stack.events(workflow_id)) == events_before


def test_a_spent_approval_cannot_be_replayed(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1023")
    stack.decide(approval)
    stack.drain()
    assert stack.workflow(workflow_id)["status"] == "completed"

    again = stack.decide(approval)
    assert again.status_code == 409 and again.json()["error"]["code"] == "conflict"
    record = stack.client.get(f"/v1/approvals/{approval['approval_id']}", headers=bearer("approver")).json()
    assert record["status"] == "consumed"

    # Reusing the approval for a different call, or a different invocation, fails.
    for change in (
        {"arguments": {**approval["arguments"], "supplier_id": "S-1024"}},
        {"invocation_id": "inv-x"},
    ):
        params = {
            "tenant_id": "acme",
            "approval_id": approval["approval_id"],
            "invocation_id": approval["invocation_id"],
            "agent_id": "executor",
            "tool": SET,
            "workflow_id": workflow_id,
            "arguments": approval["arguments"],
            **change,
        }
        with pytest.raises(ApprovalNotUsable):
            stack.platform.approvals.consume(**params)
    assert stack.tools.store.get_supplier("acme", "S-1024")["onboarding_status"] == "pending_review"


def test_task_abandoned_by_a_dead_worker_is_picked_up_after_its_lease(make_stack: StackFactory) -> None:
    stack = make_stack(worker_lease_seconds=5)
    workflow_id = stack.submit("S-1025").json()["workflow_id"]
    abandoned = stack.platform.queue.claim("worker-that-dies", 1)
    assert isinstance(abandoned, Task) and abandoned.workflow_id == workflow_id
    assert stack.drain() == []  # leased elsewhere: nothing to do yet
    time.sleep(1.3)
    assert stack.drain() == ["done"]
    assert stack.workflow(workflow_id)["status"] == "awaiting_approval"


def test_worker_does_not_run_a_workflow_another_worker_holds(stack: Stack) -> None:
    workflow_id = stack.submit("S-1026").json()["workflow_id"]
    with stack.platform.queue.workflow_lock(workflow_id) as held:
        assert held
        assert stack.consumer.poll_once() == "busy"
        assert stack.workflow(workflow_id)["status"] == "queued"
    make_due(stack)
    assert stack.drain() == ["done"]
    with stack.platform.db.connection() as conn:
        row = conn.execute(
            "SELECT attempts FROM tasks WHERE workflow_id::text = %s", (workflow_id,)
        ).fetchone()
    assert row["attempts"] == 1  # the contended claim did not consume an attempt


class Unreachable:
    def call(self, tool: str, arguments: dict[str, Any], *, grant: str) -> dict[str, Any]:
        raise ToolCallError("tool server unreachable")


def test_task_that_keeps_failing_is_dead_lettered_and_the_workflow_fails(make_stack: StackFactory) -> None:
    stack = make_stack(tool_client=Unreachable(), worker_max_attempts=2)
    workflow_id = stack.submit("S-1027").json()["workflow_id"]
    assert stack.drain() == ["retry"]
    make_due(stack)
    assert stack.drain() == ["retry"]
    make_due(stack)
    assert stack.drain() == ["dead"]
    workflow = stack.workflow(workflow_id)
    assert workflow["status"] == "failed" and workflow["error"]["code"] == "task_dead_lettered"
    assert "ToolCallError" in workflow["error"]["last_error"]
    assert stack.events(workflow_id)[-1]["event_type"] == "workflow.failed"
    assert stack.platform.queue.counts().get("dead", 0) >= 1
    assert stack.drain() == []  # a dead task is not retried


def test_expired_approval_cannot_be_decided_and_ends_the_workflow(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1028")
    with stack.platform.db.connection() as conn:
        conn.execute(
            "UPDATE approvals SET expires_at = now() - interval '1 second' WHERE approval_id::text = %s",
            (approval["approval_id"],),
        )
    late = stack.decide(approval)
    assert late.status_code == 409 and late.json()["error"]["code"] == "approval_expired"

    assert expire_approvals(stack.platform) >= 1
    assert expire_approvals(stack.platform) == 0
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert (workflow["status"], workflow["result"]["outcome"]["code"]) == ("rejected", "approval_expired")
    assert stack.tools.store.write_count("acme", "S-1028") == 0


def test_policy_change_after_approval_still_blocks_the_write(make_stack: StackFactory, tmp_path: Any) -> None:
    """An approval does not outlive removal of the grant it relied on."""
    from platform_config import REPO_ROOT

    original = (REPO_ROOT / "config" / "tool_policy.yaml").read_text(encoding="utf-8")
    workflow_id, approval = run_to_approval(make_stack(), "S-1029")

    revoked = tmp_path / "tool_policy.yaml"
    start = original.index("      - tool: supplier_directory_set_onboarding_status")
    end = original.index("      - tool: supplier_directory_get_supplier", start)
    revoked.write_text(original[:start] + original[end:], encoding="utf-8")

    stack = make_stack(tool_policy_path=revoked)
    stack.decide(approval)
    stack.drain()
    workflow = stack.workflow(workflow_id)
    assert (workflow["status"], workflow["result"]["outcome"]["code"]) == ("rejected", "write_denied")
    assert stack.tools.store.write_count("acme", "S-1029") == 0


def test_decision_committed_without_its_event_or_task_is_recovered(stack: Stack) -> None:
    """The API stops right after the decision is stored: no audit event, no resume task."""
    workflow_id, approval = run_to_approval(stack, "S-1024")
    stack.platform.approvals.decide(
        approval["approval_id"],
        PERSONAS["approver"],
        approve=True,
        presented_digest=approval["request_digest"],
        reason="Decision stored just before the API stopped.",
    )
    assert stack.drain() == []
    assert stack.workflow(workflow_id)["status"] == "awaiting_approval"
    assert "tool.approved" not in [e["event_type"] for e in stack.events(workflow_id)]

    assert resume_decided_approvals(stack.platform, grace_seconds=60) == 0  # too recent to touch
    assert resume_decided_approvals(stack.platform, grace_seconds=0) == 1
    assert resume_decided_approvals(stack.platform, grace_seconds=0) == 0  # a task is now in flight
    assert stack.drain() == ["done"]

    assert stack.workflow(workflow_id)["status"] == "completed"
    approved = [e for e in stack.events(workflow_id) if e["event_type"] == "tool.approved"]
    assert len(approved) == 1 and approved[0]["principal_id"] == "user-approver"
    assert stack.tools.store.write_count("acme", "S-1024") == 1
    assert resume_decided_approvals(stack.platform, grace_seconds=0) == 0


def test_reconciler_and_api_record_the_same_decision_once(stack: Stack) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1001")
    assert stack.decide(approval, "deny").status_code == 200
    record = stack.platform.approvals.get("acme", approval["approval_id"])
    assert record is not None
    from orchestration.decisions import record_decision

    assert record_decision(stack.platform, record, request_id="reconcile-duplicate", trace_id=None) is False
    stack.drain()
    denials = [e for e in stack.events(workflow_id) if e["event_type"] == "tool.denied"]
    assert len(denials) == 1


def test_submit_retry_repairs_a_workflow_stored_without_its_event_or_task(stack: Stack) -> None:
    """The API stops right after inserting the workflow; the client retries with the same key."""
    from enterprise_ai_contracts.records import WorkflowBudget

    record, created = stack.platform.workflows.create(
        tenant_id="acme",
        principal_id="user-requester",
        workflow_type="supplier_onboarding_review",
        input={
            "supplier_id": "S-1002",
            "requested_status": "approved",
            "justification": "Synthetic onboarding review for automated testing.",
        },
        budget=WorkflowBudget(),
        idempotency_key="crashed-submit-0001",
        request_id="req-first-attempt",
        trace_id=None,
        traceparent=None,
    )
    assert created and stack.drain() == [] and stack.events(record.workflow_id) == []

    retry = stack.submit("S-1002", key="crashed-submit-0001")
    assert retry.status_code == 202 and retry.json()["workflow_id"] == record.workflow_id
    again = stack.submit("S-1002", key="crashed-submit-0001")
    assert again.status_code == 202
    assert stack.drain() == ["done"]
    types = [e["event_type"] for e in stack.events(record.workflow_id)]
    assert types.count("workflow.started") == 1 and types[0] == "workflow.started"
