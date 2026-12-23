"""Recording an approval decision: audit event plus the task that resumes the workflow.

The decision itself is committed by the approval store. The two follow-up
writes here are idempotent, so the API performs them right after the decision
and the worker repeats them for any decision whose follow-up was lost.
"""

from __future__ import annotations

from enterprise_ai_contracts.events import (
    EventContext,
    ToolApproved,
    ToolDenied,
    build_event,
    with_stable_id,
)
from enterprise_ai_contracts.records import ApprovalRecord, ApprovalStatus
from orchestration.bootstrap import Platform


def record_decision(
    platform: Platform, approval: ApprovalRecord, *, request_id: str, trace_id: str | None
) -> bool:
    """Append the decision event and enqueue the resume task. Returns whether a task was added."""
    if approval.status not in (ApprovalStatus.APPROVED, ApprovalStatus.DENIED) or not approval.decided_by:
        raise ValueError("approval has no recorded decision")
    reason = approval.reason or ""
    payload: ToolApproved | ToolDenied
    if approval.status is ApprovalStatus.APPROVED:
        payload = ToolApproved(
            invocation_id=approval.invocation_id,
            approval_id=approval.approval_id,
            decided_by=approval.decided_by,
            request_digest=approval.request_digest,
            reason=reason,
        )
    else:
        payload = ToolDenied(
            invocation_id=approval.invocation_id, tool=approval.tool, denied_by="approver", reason=reason
        )
    context = EventContext(
        tenant_id=approval.tenant_id,
        principal_id=approval.decided_by,
        request_id=request_id,
        trace_id=trace_id,
        workflow_id=approval.workflow_id,
    )
    event = with_stable_id(build_event(context, payload, agent_id=approval.agent_id), approval.approval_id)
    platform.audit.append(event)
    return platform.queue.enqueue(
        approval.workflow_id, "resume", dedupe_key=f"decision:{approval.approval_id}"
    )
