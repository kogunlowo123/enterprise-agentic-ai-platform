"""Tool gateway: the only path from an agent to a tool.

Every call is authorised against policy, recorded in the tool ledger, audited,
and carried out under a single-use grant bound to the exact call. Tool results
are validated against a schema and then treated as untrusted data.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from agent_runtime import BudgetMeter, EventEmitter, WorkflowContext
from authorization import Decision, ToolPolicy
from authorization.grants import GrantSigner
from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.canonical import derive_id, digest
from enterprise_ai_contracts.events import ToolDenied, ToolExecuted, ToolRequested
from enterprise_ai_contracts.records import ToolCapability, ToolInvocationStatus
from persistence.stores import ToolLedger
from telemetry import inject_trace_headers, span, tool_decisions


class ToolCallError(Exception):
    """The tool server refused or failed the call."""

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


class ToolClient(Protocol):
    def call(self, tool: str, arguments: dict[str, Any], *, grant: str) -> dict[str, Any]: ...


class McpToolClient:
    """Calls tools on an MCP server over streamable HTTP.

    One short session per call: the grant travels in the Authorization header
    of that session and is valid for that call only.
    """

    def __init__(self, url: str, *, timeout_seconds: float) -> None:
        self._url = url
        self._timeout = timeout_seconds

    def call(self, tool: str, arguments: dict[str, Any], *, grant: str) -> dict[str, Any]:
        headers = inject_trace_headers({"Authorization": f"Bearer {grant}"})
        try:
            return asyncio.run(asyncio.wait_for(self._call(tool, arguments, headers), self._timeout + 5))
        except ToolCallError:
            raise
        except TimeoutError as exc:
            raise ToolCallError(f"tool {tool} timed out") from exc
        except Exception as exc:
            raise ToolCallError(f"tool {tool} transport failure: {type(exc).__name__}") from exc

    async def _call(self, tool: str, arguments: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        async with (
            httpx.AsyncClient(
                headers=headers, timeout=httpx.Timeout(self._timeout), follow_redirects=False
            ) as http_client,
            streamable_http_client(self._url, http_client=http_client) as (read, write, *_),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool(
                tool, arguments, read_timeout_seconds=timedelta(seconds=self._timeout)
            )
        text = " ".join(getattr(block, "text", "") for block in result.content).strip()
        if result.isError:
            raise ToolCallError(text or "tool error", refused="unauthorized" in text.lower())
        if isinstance(result.structuredContent, dict):
            return result.structuredContent
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ToolCallError(f"tool {tool} returned non-JSON content") from exc
        if not isinstance(parsed, dict):
            raise ToolCallError(f"tool {tool} returned a non-object result")
        return parsed


@dataclass(frozen=True)
class ToolOutcome:
    invocation_id: str
    tool: str
    allowed: bool
    reason: str
    result: dict[str, Any] | None = None
    deduplicated: bool = False


@dataclass(frozen=True)
class PreparedWrite:
    invocation_id: str
    idempotency_key: str
    agent_id: str
    tool: str
    arguments: dict[str, Any]
    decision: Decision


class ToolGateway:
    def __init__(
        self,
        *,
        policy: ToolPolicy,
        signer: GrantSigner,
        client: ToolClient,
        ledger: ToolLedger,
        result_models: dict[str, type[BaseModel]],
    ) -> None:
        self._policy = policy
        self._signer = signer
        self._client = client
        self._ledger = ledger
        self._result_models = result_models

    @staticmethod
    def invocation_id(context: WorkflowContext, agent_id: str, tool: str, arguments: dict[str, Any]) -> str:
        return derive_id("inv", context.tenant_id, context.workflow_id, agent_id, tool, digest(arguments))

    def _authorize(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
        expected: ToolCapability,
    ) -> tuple[str, str, Decision]:
        invocation_id = self.invocation_id(context, agent_id, tool, arguments)
        idempotency_key = derive_id("idem", invocation_id)
        decision = self._policy.decide(agent_id, tool, arguments)
        if decision.allowed and decision.capability is not expected:
            decision = Decision(
                False, f"tool is not a {expected.value} tool", decision.policy_version, decision.capability
            )
        capability = decision.capability or expected
        emitter.emit(
            ToolRequested(
                invocation_id=invocation_id,
                tool=tool,
                capability=capability,
                arguments_digest=digest(arguments),
            ),
            key=f"tool.requested:{invocation_id}",
            agent_id=agent_id,
        )
        self._ledger.record_requested(
            invocation_id=invocation_id,
            tenant_id=context.tenant_id,
            workflow_id=context.workflow_id,
            agent_id=agent_id,
            tool=tool,
            capability=capability,
            arguments_digest=digest(arguments),
            idempotency_key=idempotency_key,
        )
        tool_decisions.add(1, {attrs.TOOL_NAME: tool, attrs.TOOL_DECISION: str(decision.allowed).lower()})
        if not decision.allowed:
            self._deny(context, emitter, agent_id, invocation_id, tool, "policy", decision.reason)
        return invocation_id, idempotency_key, decision

    def _deny(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        agent_id: str,
        invocation_id: str,
        tool: str,
        denied_by: Any,
        reason: str,
    ) -> None:
        self._ledger.finish(invocation_id, context.tenant_id, ToolInvocationStatus.DENIED, {"reason": reason})
        emitter.emit(
            ToolDenied(invocation_id=invocation_id, tool=tool, denied_by=denied_by, reason=reason),
            key=f"tool.denied:{invocation_id}",
            agent_id=agent_id,
        )

    def _execute(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        *,
        agent_id: str,
        invocation_id: str,
        idempotency_key: str,
        tool: str,
        capability: ToolCapability,
        arguments: dict[str, Any],
        approval_id: str | None,
    ) -> ToolOutcome:
        grant = self._signer.mint(
            tenant_id=context.tenant_id,
            principal_id=context.principal_id,
            workflow_id=context.workflow_id,
            agent_id=agent_id,
            invocation_id=invocation_id,
            tool=tool,
            capability=capability,
            arguments=arguments,
            idempotency_key=idempotency_key,
            approval_id=approval_id,
        )
        with span(
            "tool.call",
            {
                attrs.AGENT_ID: agent_id,
                attrs.TOOL_NAME: tool,
                attrs.TOOL_CAPABILITY: capability.value,
                attrs.TOOL_INVOCATION_ID: invocation_id,
            },
        ) as current:
            try:
                raw = self._client.call(tool, arguments, grant=grant)
                result = self._result_models[tool].model_validate(raw).model_dump(mode="json")
            except ToolCallError as exc:
                if exc.refused:
                    self._deny(context, emitter, agent_id, invocation_id, tool, "tool_server", str(exc))
                    return ToolOutcome(invocation_id, tool, False, str(exc))
                self._ledger.finish(
                    invocation_id, context.tenant_id, ToolInvocationStatus.FAILED, {"error": str(exc)}
                )
                raise
            except (ValidationError, KeyError) as exc:
                self._ledger.finish(
                    invocation_id,
                    context.tenant_id,
                    ToolInvocationStatus.FAILED,
                    {"error": "result failed schema validation"},
                )
                raise ToolCallError(f"tool {tool} returned an invalid result") from exc
            deduplicated = bool(result.get("deduplicated", False))
            current.set_attribute(attrs.TOOL_DEDUPLICATED, deduplicated)
        self._ledger.finish(invocation_id, context.tenant_id, ToolInvocationStatus.EXECUTED, result)
        emitter.emit(
            ToolExecuted(
                invocation_id=invocation_id,
                tool=tool,
                capability=capability,
                idempotency_key=idempotency_key,
                result_digest=digest(result),
                deduplicated=deduplicated,
            ),
            key=f"tool.executed:{invocation_id}",
            agent_id=agent_id,
        )
        return ToolOutcome(invocation_id, tool, True, "executed", result, deduplicated)

    def call_read(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        meter: BudgetMeter,
        *,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> ToolOutcome:
        meter.before_tool_call()
        invocation_id, idempotency_key, decision = self._authorize(
            context, emitter, agent_id, tool, arguments, ToolCapability.READ
        )
        if not decision.allowed:
            return ToolOutcome(invocation_id, tool, False, decision.reason)
        return self._execute(
            context,
            emitter,
            agent_id=agent_id,
            invocation_id=invocation_id,
            idempotency_key=idempotency_key,
            tool=tool,
            capability=ToolCapability.READ,
            arguments=arguments,
            approval_id=None,
        )

    def prepare_write(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        *,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> PreparedWrite:
        """Authorise a write without executing it. Execution needs an approval."""
        invocation_id, idempotency_key, decision = self._authorize(
            context, emitter, agent_id, tool, arguments, ToolCapability.WRITE
        )
        return PreparedWrite(invocation_id, idempotency_key, agent_id, tool, arguments, decision)

    def execute_write(
        self,
        context: WorkflowContext,
        emitter: EventEmitter,
        meter: BudgetMeter,
        *,
        agent_id: str,
        tool: str,
        arguments: dict[str, Any],
        approval_id: str,
    ) -> ToolOutcome:
        """Execute a write under a consumed approval.

        Policy is evaluated again here: an approval does not outlive a policy
        change that removes the grant.
        """
        meter.before_tool_call()
        invocation_id = self.invocation_id(context, agent_id, tool, arguments)
        decision = self._policy.decide(agent_id, tool, arguments)
        if not decision.allowed or decision.capability is not ToolCapability.WRITE:
            self._deny(context, emitter, agent_id, invocation_id, tool, "policy", decision.reason)
            return ToolOutcome(invocation_id, tool, False, decision.reason)
        return self._execute(
            context,
            emitter,
            agent_id=agent_id,
            invocation_id=invocation_id,
            idempotency_key=derive_id("idem", invocation_id),
            tool=tool,
            capability=ToolCapability.WRITE,
            arguments=arguments,
            approval_id=approval_id,
        )
