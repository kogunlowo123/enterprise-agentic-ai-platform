from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel

from api_service.dependencies import PlatformDep, require_role
from api_service.errors import ApiError, request_id_of
from enterprise_ai_contracts.canonical import digest
from enterprise_ai_contracts.errors import ErrorCode
from enterprise_ai_contracts.events import (
    EventContext,
    EventEnvelope,
    WorkflowStarted,
    build_event,
    with_stable_id,
)
from enterprise_ai_contracts.records import (
    PageInfo,
    Principal,
    ToolInvocationRecord,
    WorkflowBudget,
    WorkflowRecord,
    WorkflowSubmission,
)
from identity import ROLE_AUDIT_READ, ROLE_WORKFLOW_READ, ROLE_WORKFLOW_SUBMIT
from persistence.stores import IdempotencyConflict
from telemetry import current_trace_id, current_traceparent

router = APIRouter(prefix="/v1/workflows", tags=["workflows"])


class AuditEventItem(BaseModel):
    seq: int
    event: EventEnvelope


class AuditEventPage(BaseModel):
    items: list[AuditEventItem]
    page: PageInfo


class CheckpointEntry(BaseModel):
    checkpoint_id: str | None
    created_at: str | None
    step: int | None
    next: list[str]
    awaiting_approval: bool
    outcome: str | None


class WorkflowHistory(BaseModel):
    workflow_id: str
    checkpoints: list[CheckpointEntry]
    tool_invocations: list[ToolInvocationRecord]


def _load(platform: PlatformDep, principal: Principal, workflow_id: str) -> WorkflowRecord:
    record = platform.workflows.get(principal.tenant_id, workflow_id)
    if record is None:
        # Same answer for "does not exist" and "belongs to another tenant".
        raise ApiError(ErrorCode.NOT_FOUND, "workflow not found")
    return record


@router.post("", status_code=202, response_model=WorkflowRecord, summary="Submit a workflow")
def submit_workflow(
    submission: WorkflowSubmission,
    request: Request,
    response: Response,
    platform: PlatformDep,
    principal: Annotated[Principal, Depends(require_role(ROLE_WORKFLOW_SUBMIT))],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    ],
) -> WorkflowRecord:
    request_id = request_id_of(request)
    payload: dict[str, Any] = submission.input.model_dump(mode="json")
    try:
        record, _created = platform.workflows.create(
            tenant_id=principal.tenant_id,
            principal_id=principal.principal_id,
            workflow_type=submission.workflow_type,
            input=payload,
            budget=submission.budget or WorkflowBudget(),
            idempotency_key=idempotency_key,
            request_id=request_id,
            trace_id=current_trace_id(),
            traceparent=current_traceparent(),
        )
    except IdempotencyConflict as exc:
        raise ApiError(ErrorCode.CONFLICT, str(exc)) from exc
    # The event and the task are idempotent and written on every call, so a client
    # retry after a crash between the insert and either write repairs both.
    started = build_event(
        EventContext(
            tenant_id=record.tenant_id,
            principal_id=record.principal_id,
            request_id=record.request_id,
            trace_id=record.trace_id,
            workflow_id=record.workflow_id,
        ),
        WorkflowStarted(workflow_type=record.workflow_type, input_digest=digest(payload)),
    )
    platform.audit.append(with_stable_id(started, "submitted"))
    platform.queue.enqueue(record.workflow_id, "start", dedupe_key=f"start:{record.workflow_id}")
    response.headers["Location"] = f"/v1/workflows/{record.workflow_id}"
    return record


@router.get("/{workflow_id}", response_model=WorkflowRecord, summary="Get a workflow")
def get_workflow(
    workflow_id: str,
    platform: PlatformDep,
    principal: Annotated[Principal, Depends(require_role(ROLE_WORKFLOW_READ))],
) -> WorkflowRecord:
    return _load(platform, principal, workflow_id)


@router.get("/{workflow_id}/events", response_model=AuditEventPage, summary="List a workflow's audit events")
def list_events(
    workflow_id: str,
    platform: PlatformDep,
    principal: Annotated[Principal, Depends(require_role(ROLE_AUDIT_READ))],
    cursor: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AuditEventPage:
    _load(platform, principal, workflow_id)
    rows = platform.audit.list_for_workflow(principal.tenant_id, workflow_id, after_seq=cursor, limit=limit)
    next_cursor = str(rows[-1][0]) if len(rows) == limit else None
    return AuditEventPage(
        items=[AuditEventItem(seq=seq, event=event) for seq, event in rows],
        page=PageInfo(limit=limit, next_cursor=next_cursor),
    )


@router.get(
    "/{workflow_id}/history",
    response_model=WorkflowHistory,
    summary="Replay view: checkpoint timeline and tool invocations",
)
def get_history(
    workflow_id: str,
    platform: PlatformDep,
    principal: Annotated[Principal, Depends(require_role(ROLE_AUDIT_READ))],
) -> WorkflowHistory:
    _load(platform, principal, workflow_id)
    return WorkflowHistory(
        workflow_id=workflow_id,
        checkpoints=[CheckpointEntry.model_validate(entry) for entry in platform.engine.history(workflow_id)],
        tool_invocations=platform.ledger.list_for_workflow(principal.tenant_id, workflow_id),
    )
