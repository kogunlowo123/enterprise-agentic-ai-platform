"""Contract every model provider adapter must satisfy, run against the mock.

A real adapter is added to ``PROVIDERS`` and must pass the same tests.
"""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest

from agent_runtime.prompts import PromptRegistry
from agents import executor, mock_responders, planner, researcher, reviewer, security_coordinator, supervisor
from enterprise_ai_contracts.export import build_schemas
from enterprise_ai_contracts.records import ModelRequest
from model_gateway.providers import ModelProvider
from model_gateway.providers.mock import MockProvider

PROMPTS = PromptRegistry(Path(__file__).resolve().parents[2] / "prompts")
PROVIDERS: dict[str, ModelProvider] = {"mock": MockProvider(mock_responders())}
REQUEST = {"supplier_id": "S-1001", "requested_status": "approved", "justification": "Reviewed and ready."}
FINDINGS = {
    "supplier_found": True,
    "supplier_name": "N",
    "current_status": "pending_review",
    "screening_completed": True,
    "screening_hit": False,
    "untrusted_instructions_detected": False,
    "summary": "ok",
}
CASES = [
    (supervisor.AGENT, {"workflow_type": "supplier_onboarding_review", "request": REQUEST}),
    (planner.AGENT, {"objective": "Review supplier.", "request": REQUEST}),
    (researcher.NEXT_ACTION, {"request": REQUEST, "allowed_tools": [], "evidence": {}, "denied": []}),
    (researcher.SUMMARIZE, {"request": REQUEST, "evidence": {}, "denied": []}),
    (security_coordinator.AGENT, {"request": REQUEST, "findings": FINDINGS, "denied_tool_calls": []}),
    (executor.AGENT, {"request": REQUEST, "assessment": {"decision": "proceed_with_approval"}}),
    (reviewer.AGENT, {"request": REQUEST, "observed": {"onboarding_status": "approved"}}),
]


@pytest.mark.parametrize("provider", PROVIDERS.values(), ids=list(PROVIDERS))
@pytest.mark.parametrize("case", CASES, ids=lambda c: c[0].prompt_id)
def test_provider_returns_a_contract_response_satisfying_the_agent_schema(
    provider: ModelProvider, case: tuple[object, dict[str, object]]
) -> None:
    agent, variables = case
    prompt = PROMPTS.get(agent.prompt_id)  # type: ignore[attr-defined]
    rendered = prompt.render(variables)
    request = ModelRequest(
        alias=agent.alias,  # type: ignore[attr-defined]
        prompt_id=rendered.prompt_id,
        prompt_version=rendered.version,
        prompt_sha256=rendered.sha256,
        rendered_prompt=rendered.rendered,
        variables=variables,
        output_schema=agent.output_model.model_json_schema(),  # type: ignore[attr-defined]
        timeout_seconds=5,
    )
    response = provider.complete(request, "model-under-test")
    jsonschema.validate(
        response.model_dump(mode="json"), build_schemas()["records/model_response.schema.json"]
    )
    agent.output_model.model_validate(response.output)  # type: ignore[attr-defined]
    assert response.usage.input_tokens > 0 and response.usage.output_tokens > 0
    assert provider.complete(request, "model-under-test") == response
