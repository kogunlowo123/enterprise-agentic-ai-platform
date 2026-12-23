"""Telemetry attribute names shared by every service.

``gen_ai.*`` names follow the OpenTelemetry generative-AI semantic conventions.
``enterprise_ai.*`` names are this portfolio's extension namespace. Attribute
values must be identifiers, counts or digests: never prompts, documents, tool
arguments or credentials.
"""

from __future__ import annotations

TENANT_ID = "enterprise_ai.tenant.id"
PRINCIPAL_ID = "enterprise_ai.principal.id"
REQUEST_ID = "enterprise_ai.request.id"
WORKFLOW_ID = "enterprise_ai.workflow.id"
WORKFLOW_TYPE = "enterprise_ai.workflow.type"
AGENT_ID = "enterprise_ai.agent.id"
AGENT_STEP = "enterprise_ai.agent.step"
TOOL_NAME = "enterprise_ai.tool.name"
TOOL_CAPABILITY = "enterprise_ai.tool.capability"
TOOL_INVOCATION_ID = "enterprise_ai.tool.invocation_id"
TOOL_DECISION = "enterprise_ai.tool.decision"
TOOL_DEDUPLICATED = "enterprise_ai.tool.deduplicated"
APPROVAL_ID = "enterprise_ai.approval.id"
MODEL_ALIAS = "enterprise_ai.model.alias"
MODEL_SIMULATED = "enterprise_ai.model.simulated"
PROMPT_ID = "enterprise_ai.prompt.id"
PROMPT_VERSION = "enterprise_ai.prompt.version"

GEN_AI_SYSTEM = "gen_ai.system"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"

ALL_ATTRIBUTES = frozenset(
    value for name, value in globals().items() if name.isupper() and isinstance(value, str)
)
