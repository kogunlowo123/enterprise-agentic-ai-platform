from __future__ import annotations

import pytest
from pydantic import ValidationError

from enterprise_ai_contracts.canonical import canonical_json, derive_id, digest
from enterprise_ai_contracts.events import (
    PAYLOAD_MODELS,
    EventContext,
    EventType,
    ToolDenied,
    WorkflowStarted,
    build_event,
    validate_event,
)
from enterprise_ai_contracts.records import Principal, WorkflowBudget, WorkflowSubmission

CONTEXT = EventContext(tenant_id="acme", principal_id="user-1", request_id="req-12345678", workflow_id="wf-1")


def test_digest_is_independent_of_key_order_and_whitespace() -> None:
    assert digest({"b": 1, "a": [1, 2]}) == digest({"a": [1, 2], "b": 1})
    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'


def test_digest_changes_with_any_value() -> None:
    assert digest({"status": "approved"}) != digest({"status": "rejected"})


def test_derived_ids_are_stable_and_namespaced() -> None:
    assert derive_id("inv", "acme", "wf", {"a": 1}) == derive_id("inv", "acme", "wf", {"a": 1})
    assert derive_id("inv", "x") != derive_id("idem", "x")


def test_every_event_type_has_a_payload_model() -> None:
    assert set(PAYLOAD_MODELS) == set(EventType)


def test_build_event_selects_type_from_payload_and_round_trips() -> None:
    event = build_event(CONTEXT, WorkflowStarted(workflow_type="x", input_digest="d"))
    assert event.event_type is EventType.WORKFLOW_STARTED
    assert validate_event(event.model_dump(mode="json")) == event


def test_validate_event_rejects_payload_of_another_type() -> None:
    event = build_event(CONTEXT, WorkflowStarted(workflow_type="x", input_digest="d"))
    raw = event.model_dump(mode="json")
    raw["event_type"] = EventType.TOOL_DENIED.value
    with pytest.raises(ValidationError):
        validate_event(raw)


def test_payloads_reject_unknown_fields_and_bad_enums() -> None:
    with pytest.raises(ValidationError):
        ToolDenied(invocation_id="i", tool="t", denied_by="nobody", reason="r")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        WorkflowStarted(workflow_type="x", input_digest="d", extra="no")  # type: ignore[call-arg]


@pytest.mark.parametrize("tenant", ["Acme", "acme corp", "", "-acme", "a" * 65])
def test_principal_rejects_malformed_tenant_ids(tenant: str) -> None:
    with pytest.raises(ValidationError):
        Principal(principal_id="u", tenant_id=tenant)


def test_submission_rejects_caller_supplied_tenant_or_roles() -> None:
    body = {
        "workflow_type": "supplier_onboarding_review",
        "input": {
            "supplier_id": "S-1001",
            "requested_status": "approved",
            "justification": "A valid justification.",
        },
    }
    WorkflowSubmission.model_validate(body)
    for injected in ({"tenant_id": "globex"}, {"roles": ["approval.decide"]}):
        with pytest.raises(ValidationError):
            WorkflowSubmission.model_validate({**body, **injected})
    with pytest.raises(ValidationError):
        WorkflowSubmission.model_validate({**body, "input": {**body["input"], "supplier_id": "S-1; DROP"}})


def test_budget_bounds_are_enforced() -> None:
    with pytest.raises(ValidationError):
        WorkflowBudget(max_steps=0)
    with pytest.raises(ValidationError):
        WorkflowBudget(max_estimated_cost_usd=-1)
