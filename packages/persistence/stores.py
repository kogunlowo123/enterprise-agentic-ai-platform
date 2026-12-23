"""Workflow, tool-ledger and approval stores.

Every read and write is scoped by ``tenant_id``. A caller that asks for another
tenant's row gets ``None``, indistinguishable from a row that does not exist.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from enterprise_ai_contracts.canonical import digest, new_id
from enterprise_ai_contracts.records import (
    ApprovalRecord,
    ApprovalStatus,
    ToolCapability,
    ToolInvocationRecord,
    ToolInvocationStatus,
    WorkflowBudget,
    WorkflowRecord,
    WorkflowStatus,
)
from persistence import Database, Row


class IdempotencyConflict(Exception):
    """The idempotency key was already used with a different request body."""


def _workflow(row: Row) -> WorkflowRecord:
    return WorkflowRecord(
        workflow_id=str(row["workflow_id"]),
        tenant_id=row["tenant_id"],
        principal_id=row["principal_id"],
        workflow_type=row["workflow_type"],
        status=WorkflowStatus(row["status"]),
        input=row["input"],
        budget=WorkflowBudget.model_validate(row["budget"]),
        result=row["result"],
        error=row["error"],
        request_id=row["request_id"],
        trace_id=row["trace_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class WorkflowStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        workflow_type: str,
        input: dict[str, Any],
        budget: WorkflowBudget,
        idempotency_key: str,
        request_id: str,
        trace_id: str | None,
        traceparent: str | None,
    ) -> tuple[WorkflowRecord, bool]:
        """Insert a workflow. Returns ``(record, created)``.

        Repeating a request with the same idempotency key, caller, body and
        budget returns the original record. The same key from another principal,
        or with a different body or budget, is a conflict: a key never hands
        one caller's workflow to another.
        """
        input_digest = digest(
            {"workflow_type": workflow_type, "input": input, "budget": budget.model_dump(mode="json")}
        )
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                INSERT INTO workflows (workflow_id, tenant_id, principal_id, workflow_type, status, input,
                    input_digest, budget, idempotency_key, request_id, trace_id, traceparent)
                VALUES (%s, %s, %s, %s, 'queued', %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                RETURNING *
                """,
                (
                    new_id(),
                    tenant_id,
                    principal_id,
                    workflow_type,
                    Jsonb(input),
                    input_digest,
                    Jsonb(budget.model_dump()),
                    idempotency_key,
                    request_id,
                    trace_id,
                    traceparent,
                ),
            ).fetchone()
            if row is not None:
                return _workflow(row), True
            existing = conn.execute(
                "SELECT * FROM workflows WHERE tenant_id = %s AND idempotency_key = %s",
                (tenant_id, idempotency_key),
            ).fetchone()
        if (
            existing is None
            or existing["principal_id"] != principal_id
            or existing["input_digest"] != input_digest
        ):
            raise IdempotencyConflict("idempotency key reused with a different request")
        return _workflow(existing), False

    def get(self, tenant_id: str, workflow_id: str) -> WorkflowRecord | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM workflows WHERE tenant_id = %s AND workflow_id::text = %s",
                (tenant_id, workflow_id),
            ).fetchone()
        return _workflow(row) if row else None

    def get_for_worker(self, workflow_id: str) -> tuple[WorkflowRecord, str | None] | None:
        """Load a workflow by id for the worker, with its stored trace context.

        The worker is not acting for a caller, so there is no tenant to filter
        on; the tenant it then operates under is the one stored on the row.
        """
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM workflows WHERE workflow_id::text = %s", (workflow_id,)
            ).fetchone()
        return (_workflow(row), row["traceparent"]) if row else None

    def set_status(
        self,
        workflow_id: str,
        status: WorkflowStatus,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                """
                UPDATE workflows SET status = %s, result = COALESCE(%s, result),
                    error = COALESCE(%s, error), updated_at = now()
                WHERE workflow_id::text = %s AND status NOT IN ('completed','rejected','failed')
                """,
                (
                    status.value,
                    Jsonb(result) if result is not None else None,
                    Jsonb(error) if error is not None else None,
                    workflow_id,
                ),
            )


def _invocation(row: Row) -> ToolInvocationRecord:
    return ToolInvocationRecord(
        invocation_id=row["invocation_id"],
        tenant_id=row["tenant_id"],
        workflow_id=str(row["workflow_id"]),
        agent_id=row["agent_id"],
        tool=row["tool"],
        capability=ToolCapability(row["capability"]),
        arguments_digest=row["arguments_digest"],
        idempotency_key=row["idempotency_key"],
        status=ToolInvocationStatus(row["status"]),
        result=row["result"],
        created_at=row["created_at"],
        completed_at=row["completed_at"],
    )


class ToolLedger:
    """One row per tool invocation the platform has considered."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record_requested(
        self,
        *,
        invocation_id: str,
        tenant_id: str,
        workflow_id: str,
        agent_id: str,
        tool: str,
        capability: ToolCapability,
        arguments_digest: str,
        idempotency_key: str,
    ) -> ToolInvocationRecord:
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO tool_invocations (invocation_id, tenant_id, workflow_id, agent_id, tool,
                    capability, arguments_digest, idempotency_key, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'requested')
                ON CONFLICT (invocation_id) DO NOTHING
                """,
                (
                    invocation_id,
                    tenant_id,
                    workflow_id,
                    agent_id,
                    tool,
                    capability.value,
                    arguments_digest,
                    idempotency_key,
                ),
            )
            row = conn.execute(
                "SELECT * FROM tool_invocations WHERE invocation_id = %s AND tenant_id = %s",
                (invocation_id, tenant_id),
            ).fetchone()
        if row is None:
            raise LookupError("tool invocation id collides with another tenant")
        return _invocation(row)

    def finish(
        self,
        invocation_id: str,
        tenant_id: str,
        status: ToolInvocationStatus,
        result: dict[str, Any] | None = None,
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                """
                UPDATE tool_invocations SET status = %s, result = %s, completed_at = now()
                WHERE invocation_id = %s AND tenant_id = %s AND status <> 'executed'
                """,
                (status.value, Jsonb(result) if result is not None else None, invocation_id, tenant_id),
            )

    def list_for_workflow(self, tenant_id: str, workflow_id: str) -> list[ToolInvocationRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tool_invocations WHERE tenant_id = %s AND workflow_id::text = %s
                ORDER BY created_at, invocation_id
                """,
                (tenant_id, workflow_id),
            ).fetchall()
        return [_invocation(row) for row in rows]


def _approval(row: Row) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=str(row["approval_id"]),
        tenant_id=row["tenant_id"],
        workflow_id=str(row["workflow_id"]),
        invocation_id=row["invocation_id"],
        requested_by=row["requested_by"],
        agent_id=row["agent_id"],
        tool=row["tool"],
        arguments=row["arguments"],
        request_digest=row["request_digest"],
        status=ApprovalStatus(row["status"]),
        expires_at=row["expires_at"],
        decided_by=row["decided_by"],
        decided_at=row["decided_at"],
        reason=row["reason"],
        consumed_at=row["consumed_at"],
        created_at=row["created_at"],
    )


class ApprovalStore:
    """State transitions are single conditional UPDATEs, so two concurrent
    callers cannot both win the same transition."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create_if_absent(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        invocation_id: str,
        requested_by: str,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
        request_digest: str,
        expires_at: datetime,
    ) -> tuple[ApprovalRecord, bool]:
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                INSERT INTO approvals (approval_id, tenant_id, workflow_id, invocation_id, requested_by,
                    agent_id, tool, arguments, request_digest, status, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s)
                ON CONFLICT (invocation_id) DO NOTHING
                RETURNING *
                """,
                (
                    new_id(),
                    tenant_id,
                    workflow_id,
                    invocation_id,
                    requested_by,
                    agent_id,
                    tool,
                    Jsonb(arguments),
                    request_digest,
                    expires_at,
                ),
            ).fetchone()
            if row is not None:
                return _approval(row), True
            existing = conn.execute(
                "SELECT * FROM approvals WHERE invocation_id = %s AND tenant_id = %s",
                (invocation_id, tenant_id),
            ).fetchone()
        if existing is None:
            raise LookupError("approval invocation id collides with another tenant")
        return _approval(existing), False

    def get(self, tenant_id: str, approval_id: str) -> ApprovalRecord | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM approvals WHERE tenant_id = %s AND approval_id::text = %s",
                (tenant_id, approval_id),
            ).fetchone()
        return _approval(row) if row else None

    def list_for_tenant(
        self, tenant_id: str, status: ApprovalStatus | None, limit: int = 50
    ) -> list[ApprovalRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM approvals
                WHERE tenant_id = %s AND (%s::text IS NULL OR status = %s)
                ORDER BY created_at DESC LIMIT %s
                """,
                (tenant_id, status.value if status else None, status.value if status else None, limit),
            ).fetchall()
        return [_approval(row) for row in rows]

    def decide(
        self, tenant_id: str, approval_id: str, *, approved: bool, decided_by: str, reason: str
    ) -> ApprovalRecord | None:
        """pending -> approved|denied, only while unexpired. ``None`` if no row moved."""
        with self._db.connection() as conn:
            row = conn.execute(
                """
                UPDATE approvals SET status = %s, decided_by = %s, decided_at = now(), reason = %s
                WHERE tenant_id = %s AND approval_id::text = %s AND status = 'pending'
                    AND expires_at > now()
                RETURNING *
                """,
                ("approved" if approved else "denied", decided_by, reason, tenant_id, approval_id),
            ).fetchone()
        return _approval(row) if row else None

    def consume(
        self, tenant_id: str, approval_id: str, *, invocation_id: str, request_digest: str
    ) -> ApprovalRecord | None:
        """approved -> consumed for the bound invocation and digest only."""
        with self._db.connection() as conn:
            row = conn.execute(
                """
                UPDATE approvals SET status = 'consumed', consumed_at = now()
                WHERE tenant_id = %s AND approval_id::text = %s AND status = 'approved'
                    AND invocation_id = %s AND request_digest = %s AND expires_at > now()
                RETURNING *
                """,
                (tenant_id, approval_id, invocation_id, request_digest),
            ).fetchone()
        return _approval(row) if row else None

    def decided_without_resume(self, grace_seconds: float) -> list[ApprovalRecord]:
        """Decisions whose workflow still waits and has no task in flight."""
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT a.* FROM approvals a
                JOIN workflows w ON w.workflow_id = a.workflow_id
                WHERE a.status IN ('approved','denied')
                  AND w.status = 'awaiting_approval'
                  AND a.decided_at <= now() - make_interval(secs => %s)
                  AND NOT EXISTS (
                      SELECT 1 FROM tasks t
                      WHERE t.workflow_id = a.workflow_id AND t.status IN ('queued','leased')
                  )
                ORDER BY a.decided_at
                LIMIT 100
                """,
                (grace_seconds,),
            ).fetchall()
        return [_approval(row) for row in rows]

    def expire_due(self) -> list[ApprovalRecord]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                UPDATE approvals SET status = 'expired'
                WHERE status IN ('pending','approved') AND expires_at <= now()
                RETURNING *
                """
            ).fetchall()
        return [_approval(row) for row in rows]
