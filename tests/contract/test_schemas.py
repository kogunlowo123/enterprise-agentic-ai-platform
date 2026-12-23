"""Contract tests: committed schemas match the models, and real payloads
produced by the code validate against the committed files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from enterprise_ai_contracts import CONTRACT_VERSION, events
from enterprise_ai_contracts.compatibility import compare_directories
from enterprise_ai_contracts.export import SCHEMA_ROOT, build_schemas, find_drift, write_schemas
from enterprise_ai_contracts.records import ToolCapability

CONTEXT = events.EventContext(
    tenant_id="acme", principal_id="user-1", request_id="req-12345678", trace_id="0" * 32, workflow_id="wf-1"
)

SAMPLES: list[events.Payload] = [
    events.WorkflowStarted(workflow_type="supplier_onboarding_review", input_digest="d"),
    events.WorkflowCompleted(outcome="completed", summary="done"),
    events.WorkflowFailed(error_code="budget_exceeded", message="max_steps"),
    events.AgentStepStarted(step=1),
    events.AgentStepCompleted(step=1, outcome="ok"),
    events.ToolRequested(invocation_id="i", tool="t", capability=ToolCapability.READ, arguments_digest="d"),
    events.ToolApprovalRequested(
        invocation_id="i",
        approval_id="a",
        tool="t",
        request_digest="d",
        expires_at="2030-01-01T00:00:00Z",  # type: ignore[arg-type]
    ),
    events.ToolApproved(invocation_id="i", approval_id="a", decided_by="u", request_digest="d", reason="ok"),
    events.ToolDenied(invocation_id="i", tool="t", denied_by="policy", reason="not granted"),
    events.ToolExecuted(
        invocation_id="i", tool="t", capability=ToolCapability.WRITE, idempotency_key="k", result_digest="d"
    ),
    events.ModelInvoked(
        alias="small",
        provider="mock",
        model="mock-small",
        prompt_id="p",
        prompt_version="v1",
        prompt_sha256="0" * 64,
        input_tokens=1,
        output_tokens=1,
        simulated=True,
    ),
    events.RetrievalPerformed(
        query_digest="d", strategy="hybrid", candidate_count=10, returned_count=3, acl_filtered_count=2
    ),
    events.EvaluationCompleted(evaluation_id="e", subject="s", metric="groundedness", score=0.9, passed=True),
    events.SecurityFindingRaised(
        finding_id="f",
        severity="high",
        category="prompt_injection",
        component="researcher",
        evidence_digest="d",
    ),
    events.CostUsageRecorded(
        alias="small",
        input_tokens=1,
        output_tokens=1,
        estimated_cost_usd=0.0001,
        pricing_version="simulated-v1",
        simulated=True,
    ),
]


def load(relative: str) -> dict[str, Any]:
    return dict(json.loads((SCHEMA_ROOT / relative).read_text(encoding="utf-8")))


def test_committed_schemas_match_the_models() -> None:
    assert find_drift(SCHEMA_ROOT) == [], "run: python -m enterprise_ai_contracts.export"


def test_every_schema_is_a_valid_draft_2020_12_schema_with_version_metadata() -> None:
    for relative, schema in build_schemas().items():
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema["x-contract-version"] == CONTRACT_VERSION, relative
        assert schema["$id"].endswith(relative)


def test_samples_cover_every_event_type() -> None:
    assert {type(sample) for sample in SAMPLES} == set(events.PAYLOAD_MODELS.values())


@pytest.mark.parametrize("payload", SAMPLES, ids=lambda p: type(p).__name__)
def test_emitted_events_validate_against_committed_schemas(payload: events.Payload) -> None:
    event = events.build_event(CONTEXT, payload, agent_id="researcher").model_dump(mode="json")
    jsonschema.validate(event, load("events/event_envelope.schema.json"))
    jsonschema.validate(event["payload"], load(f"events/payloads/{event['event_type']}.schema.json"))


def test_schema_rejects_events_with_unknown_fields() -> None:
    event = events.build_event(CONTEXT, SAMPLES[0]).model_dump(mode="json")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**event, "debug": True}, load("events/event_envelope.schema.json"))


def test_error_envelope_schema_accepts_api_error_shape() -> None:
    body = {
        "error": {"code": "forbidden", "message": "m", "request_id": "r", "trace_id": None, "details": []}
    }
    jsonschema.validate(body, load("errors/error_envelope.schema.json"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"error": {**body["error"], "code": "teapot"}}, load("errors/error_envelope.schema.json")
        )


def test_current_models_are_backward_compatible_with_committed_schemas(tmp_path: Path) -> None:
    write_schemas(tmp_path)
    report = compare_directories(SCHEMA_ROOT, tmp_path)
    assert report.compatible, report.breaking
