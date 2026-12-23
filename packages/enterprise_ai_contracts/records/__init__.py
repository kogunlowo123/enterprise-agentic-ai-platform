"""Durable record contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Contract(BaseModel):
    """Base for every contract model: closed to unknown fields, immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# --- identity ---------------------------------------------------------------


class PrincipalType(StrEnum):
    USER = "user"
    SERVICE = "service"


class Principal(Contract):
    """The authenticated caller, resolved at the gateway from a verified token."""

    principal_id: Annotated[str, Field(min_length=1, max_length=128)]
    tenant_id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")]
    principal_type: PrincipalType = PrincipalType.USER
    roles: frozenset[str] = frozenset()


# --- budgets ----------------------------------------------------------------


class WorkflowBudget(Contract):
    max_steps: Annotated[int, Field(ge=1, le=200)] = 12
    max_duration_seconds: Annotated[int, Field(ge=1, le=86_400)] = 900
    max_model_calls: Annotated[int, Field(ge=0, le=500)] = 12
    max_tool_calls: Annotated[int, Field(ge=0, le=500)] = 10
    max_estimated_cost_usd: Annotated[float, Field(ge=0, le=1_000)] = 0.50


class BudgetUsage(Contract):
    steps: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0


# --- workflows --------------------------------------------------------------


class WorkflowStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    REJECTED = "rejected"
    FAILED = "failed"


TERMINAL_STATUSES = frozenset({WorkflowStatus.COMPLETED, WorkflowStatus.REJECTED, WorkflowStatus.FAILED})


class SupplierOnboardingInput(Contract):
    supplier_id: Annotated[str, Field(pattern=r"^S-\d{4}$")]
    requested_status: Literal["approved", "rejected"]
    justification: Annotated[str, Field(min_length=10, max_length=500)]


class WorkflowSubmission(Contract):
    workflow_type: Literal["supplier_onboarding_review"]
    input: SupplierOnboardingInput
    budget: WorkflowBudget | None = None


class WorkflowRecord(Contract):
    workflow_id: str
    tenant_id: str
    principal_id: str
    workflow_type: str
    status: WorkflowStatus
    input: dict[str, Any]
    budget: WorkflowBudget
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    request_id: str
    trace_id: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


# --- tools ------------------------------------------------------------------


class ToolCapability(StrEnum):
    READ = "read"
    WRITE = "write"


class ToolInvocationStatus(StrEnum):
    REQUESTED = "requested"
    DENIED = "denied"
    EXECUTED = "executed"
    FAILED = "failed"


class ToolInvocationRecord(Contract):
    invocation_id: str
    tenant_id: str
    workflow_id: str
    agent_id: str
    tool: str
    capability: ToolCapability
    arguments_digest: str
    idempotency_key: str
    status: ToolInvocationStatus
    result: dict[str, Any] | None = None
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None


class ToolGrantClaims(Contract):
    """Claims of the short-lived token that authorises exactly one tool call."""

    iss: str
    aud: str
    sub: str  # agent id
    tenant_id: str
    principal_id: str
    workflow_id: str
    invocation_id: str
    tool: str
    capability: ToolCapability
    arguments_digest: str
    idempotency_key: str
    approval_id: str | None = None
    iat: int
    exp: int
    jti: str


# --- approvals --------------------------------------------------------------


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CONSUMED = "consumed"


class ApprovalRecord(Contract):
    approval_id: str
    tenant_id: str
    workflow_id: str
    invocation_id: str
    requested_by: str
    agent_id: str
    tool: str
    arguments: dict[str, Any]
    request_digest: str
    status: ApprovalStatus
    expires_at: AwareDatetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    consumed_at: datetime | None = None
    created_at: AwareDatetime


class ApprovalDecisionRequest(Contract):
    decision: Literal["approve", "deny"]
    request_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    reason: Annotated[str, Field(min_length=3, max_length=500)]


# --- model gateway ----------------------------------------------------------


class TokenUsage(Contract):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class ModelRequest(Contract):
    alias: Literal["small", "general", "strong", "judge"]
    prompt_id: str
    prompt_version: str
    prompt_sha256: str
    rendered_prompt: str
    variables: dict[str, Any]
    output_schema: dict[str, Any]
    timeout_seconds: float = Field(gt=0, le=600)


class ModelResponse(Contract):
    provider: str
    model: str
    output: dict[str, Any]
    usage: TokenUsage
    simulated: bool


# --- pagination -------------------------------------------------------------


class PageInfo(Contract):
    limit: int
    next_cursor: str | None = None
