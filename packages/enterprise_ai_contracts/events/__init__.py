"""Event contracts.

Every event shares one envelope. ``event_type`` selects the payload model; the
pair is validated together by :func:`build_event` and :func:`validate_event`.
Events defined here but emitted by other portfolio services (retrieval,
evaluation, security findings) are part of the shared vocabulary so that those
services and this one agree on shape before they are integrated.
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from enterprise_ai_contracts import CONTRACT_VERSION
from enterprise_ai_contracts.canonical import new_id, utc_now
from enterprise_ai_contracts.records import ToolCapability


class EventType(StrEnum):
    WORKFLOW_STARTED = "workflow.started"
    WORKFLOW_COMPLETED = "workflow.completed"
    WORKFLOW_FAILED = "workflow.failed"
    AGENT_STEP_STARTED = "agent.step.started"
    AGENT_STEP_COMPLETED = "agent.step.completed"
    TOOL_REQUESTED = "tool.requested"
    TOOL_APPROVAL_REQUESTED = "tool.approval.requested"
    TOOL_APPROVED = "tool.approved"
    TOOL_DENIED = "tool.denied"
    TOOL_EXECUTED = "tool.executed"
    MODEL_INVOKED = "model.invoked"
    RETRIEVAL_PERFORMED = "retrieval.performed"
    EVALUATION_COMPLETED = "evaluation.completed"
    SECURITY_FINDING_RAISED = "security.finding.raised"
    COST_USAGE_RECORDED = "cost.usage.recorded"


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkflowStarted(Payload):
    workflow_type: str
    input_digest: str


class WorkflowCompleted(Payload):
    outcome: Literal["completed", "rejected"]
    summary: str


class WorkflowFailed(Payload):
    error_code: str
    message: str


class AgentStepStarted(Payload):
    step: int
    prompt_id: str | None = None
    prompt_version: str | None = None


class AgentStepCompleted(Payload):
    step: int
    outcome: str


class ToolRequested(Payload):
    invocation_id: str
    tool: str
    capability: ToolCapability
    arguments_digest: str


class ToolApprovalRequested(Payload):
    invocation_id: str
    approval_id: str
    tool: str
    request_digest: str
    expires_at: AwareDatetime


class ToolApproved(Payload):
    invocation_id: str
    approval_id: str
    decided_by: str
    request_digest: str
    reason: str


class ToolDenied(Payload):
    invocation_id: str
    tool: str
    denied_by: Literal["policy", "approver", "tool_server", "budget"]
    reason: str


class ToolExecuted(Payload):
    invocation_id: str
    tool: str
    capability: ToolCapability
    idempotency_key: str
    result_digest: str
    deduplicated: bool = False


class ModelInvoked(Payload):
    alias: str
    provider: str
    model: str
    prompt_id: str
    prompt_version: str
    prompt_sha256: str
    input_tokens: int
    output_tokens: int
    simulated: bool


class RetrievalPerformed(Payload):
    query_digest: str
    strategy: str
    candidate_count: int
    returned_count: int
    acl_filtered_count: int


class EvaluationCompleted(Payload):
    evaluation_id: str
    subject: str
    metric: str
    score: float
    passed: bool


class SecurityFindingRaised(Payload):
    finding_id: str
    severity: Literal["info", "low", "medium", "high", "critical"]
    category: str
    component: str
    evidence_digest: str


class CostUsageRecorded(Payload):
    alias: str
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float
    pricing_version: str
    simulated: bool


PAYLOAD_MODELS: dict[EventType, type[Payload]] = {
    EventType.WORKFLOW_STARTED: WorkflowStarted,
    EventType.WORKFLOW_COMPLETED: WorkflowCompleted,
    EventType.WORKFLOW_FAILED: WorkflowFailed,
    EventType.AGENT_STEP_STARTED: AgentStepStarted,
    EventType.AGENT_STEP_COMPLETED: AgentStepCompleted,
    EventType.TOOL_REQUESTED: ToolRequested,
    EventType.TOOL_APPROVAL_REQUESTED: ToolApprovalRequested,
    EventType.TOOL_APPROVED: ToolApproved,
    EventType.TOOL_DENIED: ToolDenied,
    EventType.TOOL_EXECUTED: ToolExecuted,
    EventType.MODEL_INVOKED: ModelInvoked,
    EventType.RETRIEVAL_PERFORMED: RetrievalPerformed,
    EventType.EVALUATION_COMPLETED: EvaluationCompleted,
    EventType.SECURITY_FINDING_RAISED: SecurityFindingRaised,
    EventType.COST_USAGE_RECORDED: CostUsageRecorded,
}


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(default_factory=new_id)
    event_type: EventType
    schema_version: str = CONTRACT_VERSION
    occurred_at: AwareDatetime = Field(default_factory=utc_now)
    tenant_id: str
    principal_id: str
    request_id: str
    trace_id: str | None = None
    workflow_id: str | None = None
    agent_id: str | None = None
    payload: dict[str, Any]


class EventContext(BaseModel):
    """Correlation fields copied onto every event raised for one request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    principal_id: str
    request_id: str
    trace_id: str | None = None
    workflow_id: str | None = None


def build_event(context: EventContext, payload: Payload, *, agent_id: str | None = None) -> EventEnvelope:
    event_type = next((t for t, model in PAYLOAD_MODELS.items() if model is type(payload)), None)
    if event_type is None:
        raise TypeError(f"{type(payload).__name__} is not a registered event payload")
    return EventEnvelope(
        event_type=event_type,
        agent_id=agent_id,
        payload=payload.model_dump(mode="json"),
        **context.model_dump(),
    )


_STABLE_ID_NAMESPACE = uuid.UUID("6f1f3c52-4d0e-4d59-9a53-0d6a1b2f7c11")


def with_stable_id(event: EventEnvelope, key: str) -> EventEnvelope:
    """Give an event an id derived from its workflow, type and ``key``.

    A producer that may run twice for the same fact (a retried request, a step
    re-executed after a crash) uses this so the audit log stores the event once.
    """
    event_id = uuid.uuid5(_STABLE_ID_NAMESPACE, f"{event.workflow_id}:{event.event_type}:{key}")
    return event.model_copy(update={"event_id": str(event_id)})


def validate_event(raw: dict[str, Any]) -> EventEnvelope:
    """Validate an envelope and its payload against the registered model."""
    envelope = EventEnvelope.model_validate(raw)
    PAYLOAD_MODELS[envelope.event_type].model_validate(envelope.payload)
    return envelope
