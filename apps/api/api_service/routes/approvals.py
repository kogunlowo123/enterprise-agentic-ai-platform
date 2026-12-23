from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from api_service.dependencies import PlatformDep, require_role
from api_service.errors import ApiError, request_id_of
from approvals import ApprovalError
from enterprise_ai_contracts.errors import ErrorCode
from enterprise_ai_contracts.records import (
    ApprovalDecisionRequest,
    ApprovalRecord,
    ApprovalStatus,
    Principal,
)
from identity import ROLE_APPROVAL_DECIDE
from orchestration.decisions import record_decision
from telemetry import current_trace_id

router = APIRouter(prefix="/v1/approvals", tags=["approvals"])
Approver = Annotated[Principal, Depends(require_role(ROLE_APPROVAL_DECIDE))]


@router.get("", response_model=list[ApprovalRecord], summary="List approvals in the caller's tenant")
def list_approvals(
    platform: PlatformDep,
    principal: Approver,
    status: Annotated[ApprovalStatus | None, Query()] = None,
) -> list[ApprovalRecord]:
    return platform.approvals.list_for_tenant(principal.tenant_id, status)


@router.get("/{approval_id}", response_model=ApprovalRecord, summary="Get an approval")
def get_approval(approval_id: str, platform: PlatformDep, principal: Approver) -> ApprovalRecord:
    record = platform.approvals.get(principal.tenant_id, approval_id)
    if record is None:
        raise ApiError(ErrorCode.NOT_FOUND, "approval not found")
    return record


@router.post("/{approval_id}/decision", response_model=ApprovalRecord, summary="Approve or deny")
def decide(
    approval_id: str,
    body: ApprovalDecisionRequest,
    request: Request,
    platform: PlatformDep,
    principal: Approver,
) -> ApprovalRecord:
    try:
        record = platform.approvals.decide(
            approval_id,
            principal,
            approve=body.decision == "approve",
            presented_digest=body.request_digest,
            reason=body.reason,
        )
    except ApprovalError as exc:
        raise ApiError(ErrorCode(exc.code), str(exc)) from exc
    record_decision(platform, record, request_id=request_id_of(request), trace_id=current_trace_id())
    return record
