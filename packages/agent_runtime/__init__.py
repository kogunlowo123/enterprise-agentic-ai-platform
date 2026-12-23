"""Agent runtime: execution context, event emission, budgets and the agent runner."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from agent_runtime.prompts import PromptRegistry
from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.events import (
    CostUsageRecorded,
    EventContext,
    EventEnvelope,
    ModelInvoked,
    Payload,
    build_event,
    with_stable_id,
)
from enterprise_ai_contracts.records import BudgetUsage, WorkflowBudget
from model_gateway.routing import Alias, ModelGateway
from telemetry import span


class EventSink(Protocol):
    def append(self, event: EventEnvelope) -> None: ...


@dataclass(frozen=True)
class WorkflowContext:
    tenant_id: str
    principal_id: str
    workflow_id: str
    request_id: str
    trace_id: str | None

    def event_context(self) -> EventContext:
        return EventContext(
            tenant_id=self.tenant_id,
            principal_id=self.principal_id,
            request_id=self.request_id,
            trace_id=self.trace_id,
            workflow_id=self.workflow_id,
        )


class EventEmitter:
    """Writes workflow events to the audit sink.

    Each event has a ``key`` naming the logical occurrence within the workflow.
    The event id is derived from it, so a step that is re-executed after a
    crash re-emits the same ids and the sink stores each occurrence once.
    """

    def __init__(self, sink: EventSink, context: WorkflowContext) -> None:
        self._sink = sink
        self._context = context

    def emit(self, payload: Payload, *, key: str, agent_id: str | None = None) -> EventEnvelope:
        event = with_stable_id(build_event(self._context.event_context(), payload, agent_id=agent_id), key)
        self._sink.append(event)
        return event


class BudgetExceeded(Exception):
    def __init__(self, limit: str) -> None:
        super().__init__(f"workflow budget exceeded: {limit}")
        self.limit = limit


class BudgetMeter:
    """Tracks usage against a budget. Limits are checked before spending."""

    def __init__(self, budget: WorkflowBudget, usage: BudgetUsage, *, active_seconds: float = 0.0) -> None:
        self._budget = budget
        self._steps = usage.steps
        self._model_calls = usage.model_calls
        self._tool_calls = usage.tool_calls
        self._input_tokens = usage.input_tokens
        self._output_tokens = usage.output_tokens
        self._cost = usage.estimated_cost_usd
        self._prior_active = active_seconds
        self._started = time.monotonic()

    @property
    def active_seconds(self) -> float:
        return self._prior_active + (time.monotonic() - self._started)

    def _check_time_and_cost(self) -> None:
        if self.active_seconds > self._budget.max_duration_seconds:
            raise BudgetExceeded("max_duration_seconds")
        if self._cost > self._budget.max_estimated_cost_usd:
            raise BudgetExceeded("max_estimated_cost_usd")

    def start_step(self) -> int:
        if self._steps + 1 > self._budget.max_steps:
            raise BudgetExceeded("max_steps")
        self._check_time_and_cost()
        self._steps += 1
        return self._steps

    def before_model_call(self) -> None:
        if self._model_calls + 1 > self._budget.max_model_calls:
            raise BudgetExceeded("max_model_calls")
        self._check_time_and_cost()
        self._model_calls += 1

    def after_model_call(self, input_tokens: int, output_tokens: int, cost: float) -> None:
        self._input_tokens += input_tokens
        self._output_tokens += output_tokens
        self._cost = round(self._cost + cost, 8)

    def before_tool_call(self) -> None:
        if self._tool_calls + 1 > self._budget.max_tool_calls:
            raise BudgetExceeded("max_tool_calls")
        self._check_time_and_cost()
        self._tool_calls += 1

    def usage(self) -> BudgetUsage:
        return BudgetUsage(
            steps=self._steps,
            model_calls=self._model_calls,
            tool_calls=self._tool_calls,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            estimated_cost_usd=self._cost,
        )


@dataclass(frozen=True)
class AgentDefinition[OutputT: BaseModel]:
    """An agent is a fixed identity, one pinned prompt, a model alias and an
    output schema. Its tool permissions live in the policy file, not here."""

    agent_id: str
    prompt_id: str
    alias: Alias
    output_model: type[OutputT]


class AgentRunner:
    def __init__(self, gateway: ModelGateway, prompts: PromptRegistry) -> None:
        self._gateway = gateway
        self._prompts = prompts

    def run[OutputT: BaseModel](
        self,
        agent: AgentDefinition[OutputT],
        variables: dict[str, Any],
        *,
        meter: BudgetMeter,
        emitter: EventEmitter,
        call_key: str,
    ) -> OutputT:
        """Invoke the agent's model once and return validated output."""
        prompt = self._prompts.get(agent.prompt_id)
        rendered = prompt.render(variables)
        meter.before_model_call()
        with span("agent.model_call", {attrs.AGENT_ID: agent.agent_id, attrs.PROMPT_ID: agent.prompt_id}):
            completion = self._gateway.complete(agent.alias, rendered, variables, agent.output_model)
        usage = completion.response.usage
        meter.after_model_call(usage.input_tokens, usage.output_tokens, completion.estimated_cost_usd)
        emitter.emit(
            ModelInvoked(
                alias=completion.alias,
                provider=completion.response.provider,
                model=completion.response.model,
                prompt_id=prompt.prompt_id,
                prompt_version=prompt.version,
                prompt_sha256=prompt.sha256,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                simulated=completion.response.simulated,
            ),
            key=f"model:{call_key}",
            agent_id=agent.agent_id,
        )
        emitter.emit(
            CostUsageRecorded(
                alias=completion.alias,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                estimated_cost_usd=completion.estimated_cost_usd,
                pricing_version=completion.pricing_version,
                simulated=completion.response.simulated,
            ),
            key=f"cost:{call_key}",
            agent_id=agent.agent_id,
        )
        return completion.output
