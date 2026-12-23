"""Human approval of write operations.

An approval is bound to one tool invocation by a digest over the tenant,
workflow, invocation, agent, tool and exact arguments. The approver must
present that digest, so what they approve is provably what will run. An
approval can be consumed once, only by the invocation it was created for.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from enterprise_ai_contracts.canonical import digest, utc_now
from enterprise_ai_contracts.records import ApprovalRecord, ApprovalStatus, Principal
from identity import ROLE_APPROVAL_DECIDE
from persistence.stores import ApprovalStore


class ApprovalError(Exception):
    code = "conflict"


class ApprovalNotFound(ApprovalError):
    code = "not_found"


class ApprovalForbidden(ApprovalError):
    code = "forbidden"


class ApprovalExpired(ApprovalError):
    code = "approval_expired"


class ApprovalDigestMismatch(ApprovalError):
    code = "approval_digest_mismatch"


class ApprovalNotPending(ApprovalError):
    code = "conflict"


class ApprovalNotUsable(ApprovalError):
    """The approval cannot authorise this invocation (wrong state, binding or expired)."""


def request_digest(
    *,
    tenant_id: str,
    workflow_id: str,
    invocation_id: str,
    agent_id: str,
    tool: str,
    arguments: dict[str, Any],
) -> str:
    return digest(
        {
            "tenant_id": tenant_id,
            "workflow_id": workflow_id,
            "invocation_id": invocation_id,
            "agent_id": agent_id,
            "tool": tool,
            "arguments": arguments,
        }
    )


class ApprovalService:
    def __init__(self, store: ApprovalStore, *, ttl_seconds: int) -> None:
        self._store = store
        self._ttl = timedelta(seconds=ttl_seconds)

    def request(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        invocation_id: str,
        requested_by: str,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> tuple[ApprovalRecord, bool]:
        """Create the approval for an invocation, or return the existing one.

        Idempotent on ``invocation_id`` because the requesting workflow node is
        re-executed from its start when the workflow resumes.
        """
        return self._store.create_if_absent(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            invocation_id=invocation_id,
            requested_by=requested_by,
            agent_id=agent_id,
            tool=tool,
            arguments=arguments,
            request_digest=request_digest(
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                invocation_id=invocation_id,
                agent_id=agent_id,
                tool=tool,
                arguments=arguments,
            ),
            expires_at=utc_now() + self._ttl,
        )

    def get(self, tenant_id: str, approval_id: str) -> ApprovalRecord | None:
        return self._store.get(tenant_id, approval_id)

    def list_for_tenant(self, tenant_id: str, status: ApprovalStatus | None = None) -> list[ApprovalRecord]:
        return self._store.list_for_tenant(tenant_id, status)

    def decide(
        self,
        approval_id: str,
        approver: Principal,
        *,
        approve: bool,
        presented_digest: str,
        reason: str,
    ) -> ApprovalRecord:
        if ROLE_APPROVAL_DECIDE not in approver.roles:
            raise ApprovalForbidden("principal may not decide approvals")
        record = self._store.get(approver.tenant_id, approval_id)
        if record is None:
            raise ApprovalNotFound("approval not found")
        if record.requested_by == approver.principal_id:
            raise ApprovalForbidden("the requester may not approve their own request")
        if record.status is not ApprovalStatus.PENDING:
            raise ApprovalNotPending(f"approval is already {record.status.value}")
        if record.expires_at <= utc_now():
            raise ApprovalExpired("approval has expired")
        if presented_digest != record.request_digest:
            raise ApprovalDigestMismatch("presented digest does not match the pending request")
        decided = self._store.decide(
            approver.tenant_id,
            approval_id,
            approved=approve,
            decided_by=approver.principal_id,
            reason=reason,
        )
        if decided is None:
            # Lost a race with another decision or with expiry.
            raise ApprovalNotPending("approval is no longer pending")
        return decided

    def consume(
        self,
        *,
        tenant_id: str,
        approval_id: str,
        invocation_id: str,
        agent_id: str,
        tool: str,
        workflow_id: str,
        arguments: dict[str, Any],
    ) -> ApprovalRecord:
        """Spend an approval for exactly the invocation it was issued for.

        A repeat call for the same invocation succeeds so that a worker which
        crashed after consuming can finish; the tool's idempotency key ensures
        the write still happens once. Any other use fails.
        """
        expected = request_digest(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            invocation_id=invocation_id,
            agent_id=agent_id,
            tool=tool,
            arguments=arguments,
        )
        consumed = self._store.consume(
            tenant_id, approval_id, invocation_id=invocation_id, request_digest=expected
        )
        if consumed is not None:
            return consumed
        record = self._store.get(tenant_id, approval_id)
        if (
            record is not None
            and record.status is ApprovalStatus.CONSUMED
            and record.invocation_id == invocation_id
            and record.request_digest == expected
        ):
            return record
        state = record.status.value if record else "missing"
        raise ApprovalNotUsable(f"approval cannot authorise this invocation (state: {state})")
