"""Supplier onboarding review: the reference agentic workflow.

    supervisor -> planner -> researcher -> security_coordinator
        -> executor (propose) -> approval gate -> executor (apply) -> reviewer -> finalize

The graph is fixed in code. Models fill in content inside each step; they do
not choose which steps run, which tools exist, or what a step is permitted to
do. Any step can end the workflow early by setting ``outcome``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent_runtime import (
    AgentRunner,
    BudgetExceeded,
    BudgetMeter,
    EventEmitter,
    EventSink,
    WorkflowContext,
)
from agent_runtime.prompts import PromptError
from agent_runtime.tools import ToolGateway
from agents import executor, planner, researcher, reviewer, security_coordinator, supervisor
from agents.toolkit import GET_SUPPLIER
from approvals import ApprovalNotUsable, ApprovalService
from authorization import ToolPolicy
from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.canonical import utc_now
from enterprise_ai_contracts.events import (
    AgentStepCompleted,
    AgentStepStarted,
    ToolApprovalRequested,
    WorkflowCompleted,
    WorkflowFailed,
)
from enterprise_ai_contracts.records import ApprovalStatus, BudgetUsage, WorkflowBudget, WorkflowRecord
from model_gateway.providers import ProviderError
from model_gateway.routing import InvalidModelOutput
from telemetry import span, workflows_finished

WORKFLOW_TYPE = "supplier_onboarding_review"


class Outcome(TypedDict):
    status: Literal["completed", "rejected", "failed"]
    code: str
    summary: str


class State(TypedDict, total=False):
    workflow_id: str
    tenant_id: str
    principal_id: str
    request_id: str
    trace_id: str | None
    workflow_type: str
    request: dict[str, Any]
    budget: dict[str, Any]
    usage: dict[str, Any]
    active_seconds: float
    route: dict[str, Any]
    plan: dict[str, Any]
    evidence: dict[str, Any]
    denied_tool_calls: list[dict[str, Any]]
    findings: dict[str, Any]
    assessment: dict[str, Any]
    proposal: dict[str, Any]
    approval: dict[str, Any]
    execution: dict[str, Any]
    review: dict[str, Any]
    outcome: Outcome | None
    result: dict[str, Any]


@dataclass(frozen=True)
class WorkflowDeps:
    runner: AgentRunner
    tools: ToolGateway
    approvals: ApprovalService
    policy: ToolPolicy
    sink: EventSink


@dataclass(frozen=True)
class StepEnv:
    context: WorkflowContext
    emitter: EventEmitter
    meter: BudgetMeter


def initial_state(record: WorkflowRecord) -> State:
    return State(
        workflow_id=record.workflow_id,
        tenant_id=record.tenant_id,
        principal_id=record.principal_id,
        request_id=record.request_id,
        trace_id=record.trace_id,
        workflow_type=record.workflow_type,
        request=record.input,
        budget=record.budget.model_dump(),
        usage=BudgetUsage().model_dump(),
        active_seconds=0.0,
        denied_tool_calls=[],
        outcome=None,
    )


def _context(state: State) -> WorkflowContext:
    return WorkflowContext(
        tenant_id=state["tenant_id"],
        principal_id=state["principal_id"],
        workflow_id=state["workflow_id"],
        request_id=state["request_id"],
        trace_id=state.get("trace_id"),
    )


def _outcome(status: Literal["completed", "rejected", "failed"], code: str, summary: str) -> dict[str, Any]:
    return {"outcome": Outcome(status=status, code=code, summary=summary)}


StepFn = Callable[[State, StepEnv], dict[str, Any]]


def build_graph(deps: WorkflowDeps) -> StateGraph[State]:
    def agent_step(agent_id: str, step_name: str) -> Callable[[StepFn], Callable[[State], dict[str, Any]]]:
        def decorate(fn: StepFn) -> Callable[[State], dict[str, Any]]:
            def node(state: State) -> dict[str, Any]:
                context = _context(state)
                emitter = EventEmitter(deps.sink, context)
                meter = BudgetMeter(
                    WorkflowBudget.model_validate(state["budget"]),
                    BudgetUsage.model_validate(state["usage"]),
                    active_seconds=state.get("active_seconds", 0.0),
                )
                with span(
                    f"agent.step {step_name}",
                    {
                        attrs.AGENT_ID: agent_id,
                        attrs.WORKFLOW_ID: context.workflow_id,
                        attrs.TENANT_ID: context.tenant_id,
                    },
                ) as current:
                    try:
                        step = meter.start_step()
                        current.set_attribute(attrs.AGENT_STEP, step)
                        emitter.emit(
                            AgentStepStarted(step=step), key=f"step.started:{step_name}", agent_id=agent_id
                        )
                        update = fn(state, StepEnv(context, emitter, meter))
                        result = update.get("outcome")
                        emitter.emit(
                            AgentStepCompleted(step=step, outcome=result["code"] if result else "ok"),
                            key=f"step.completed:{step_name}",
                            agent_id=agent_id,
                        )
                    except BudgetExceeded as exc:
                        update = _outcome("failed", "budget_exceeded", str(exc))
                    except InvalidModelOutput as exc:
                        update = _outcome("failed", "invalid_model_output", str(exc))
                    except (ProviderError, PromptError) as exc:
                        update = _outcome("failed", "model_unavailable", type(exc).__name__)
                update["usage"] = meter.usage().model_dump()
                update["active_seconds"] = meter.active_seconds
                return update

            return node

        return decorate

    @agent_step("supervisor", "supervisor")
    def supervisor_node(state: State, env: StepEnv) -> dict[str, Any]:
        route = deps.runner.run(
            supervisor.AGENT,
            {"workflow_type": state["workflow_type"], "request": state["request"]},
            meter=env.meter,
            emitter=env.emitter,
            call_key="supervisor",
        )
        if not route.supported or route.path != "agentic_workflow":
            return {
                "route": route.model_dump(),
                **_outcome("rejected", "unsupported_request", route.objective),
            }
        return {"route": route.model_dump()}

    @agent_step("planner", "planner")
    def planner_node(state: State, env: StepEnv) -> dict[str, Any]:
        plan = deps.runner.run(
            planner.AGENT,
            {"objective": state["route"]["objective"], "request": state["request"]},
            meter=env.meter,
            emitter=env.emitter,
            call_key="planner",
        )
        problems = planner.plan_violations(plan)
        if problems:
            return {"plan": plan.model_dump(), **_outcome("failed", "invalid_plan", "; ".join(problems))}
        return {"plan": plan.model_dump()}

    @agent_step("researcher", "researcher")
    def researcher_node(state: State, env: StepEnv) -> dict[str, Any]:
        evidence: dict[str, Any] = {}
        denied: list[dict[str, Any]] = []
        allowed_tools = deps.policy.tools_for("researcher")
        for round_number in range(researcher.MAX_ROUNDS):
            action = deps.runner.run(
                researcher.NEXT_ACTION,
                {
                    "request": state["request"],
                    "allowed_tools": allowed_tools,
                    "evidence": evidence,
                    "denied": denied,
                },
                meter=env.meter,
                emitter=env.emitter,
                call_key=f"researcher.next:{round_number}",
            )
            if action.done or not action.tool_requests:
                break
            for request in action.tool_requests:
                outcome = deps.tools.call_read(
                    env.context,
                    env.emitter,
                    env.meter,
                    agent_id="researcher",
                    tool=request.tool,
                    arguments=request.arguments,
                )
                if outcome.allowed:
                    evidence[request.tool] = outcome.result
                else:
                    denied.append(
                        {
                            "tool": request.tool,
                            "reason": outcome.reason,
                            "invocation_id": outcome.invocation_id,
                        }
                    )
        findings = deps.runner.run(
            researcher.SUMMARIZE,
            {"request": state["request"], "evidence": evidence, "denied": denied},
            meter=env.meter,
            emitter=env.emitter,
            call_key="researcher.summarize",
        )
        return {"evidence": evidence, "denied_tool_calls": denied, "findings": findings.model_dump()}

    @agent_step("security_coordinator", "security_coordinator")
    def security_node(state: State, env: StepEnv) -> dict[str, Any]:
        opinion = deps.runner.run(
            security_coordinator.AGENT,
            {
                "request": state["request"],
                "findings": state["findings"],
                "denied_tool_calls": state["denied_tool_calls"],
            },
            meter=env.meter,
            emitter=env.emitter,
            call_key="security_coordinator",
        )
        assessment = security_coordinator.combine(state["request"], state["findings"], opinion)
        update: dict[str, Any] = {"assessment": assessment.model_dump()}
        if assessment.decision == "block":
            update.update(_outcome("rejected", assessment.block_code or "blocked", assessment.reasons[0]))
        return update

    @agent_step("executor", "executor.propose")
    def executor_propose_node(state: State, env: StepEnv) -> dict[str, Any]:
        proposal = deps.runner.run(
            executor.AGENT,
            {"request": state["request"], "assessment": state["assessment"]},
            meter=env.meter,
            emitter=env.emitter,
            call_key="executor.propose",
        )
        problems = executor.proposal_violations(proposal, state["request"])
        if problems:
            return _outcome("failed", "proposal_mismatch", "; ".join(problems))
        prepared = deps.tools.prepare_write(
            env.context, env.emitter, agent_id="executor", tool=proposal.tool, arguments=proposal.arguments
        )
        if not prepared.decision.allowed:
            return _outcome("rejected", "policy_denied", prepared.decision.reason)
        if not prepared.decision.requires_approval:
            return _outcome("failed", "policy_misconfigured", "write grant does not require approval")
        approval, _created = deps.approvals.request(
            tenant_id=env.context.tenant_id,
            workflow_id=env.context.workflow_id,
            invocation_id=prepared.invocation_id,
            requested_by=env.context.principal_id,
            agent_id="executor",
            tool=prepared.tool,
            arguments=prepared.arguments,
        )
        env.emitter.emit(
            ToolApprovalRequested(
                invocation_id=prepared.invocation_id,
                approval_id=approval.approval_id,
                tool=prepared.tool,
                request_digest=approval.request_digest,
                expires_at=approval.expires_at,
            ),
            key=f"approval.requested:{approval.approval_id}",
            agent_id="executor",
        )
        return {
            "proposal": proposal.model_dump(),
            "approval": {
                "approval_id": approval.approval_id,
                "invocation_id": prepared.invocation_id,
                "request_digest": approval.request_digest,
                "status": approval.status.value,
            },
        }

    def approval_gate_node(state: State) -> dict[str, Any]:
        """Pause until a human decides. The resume value is only a wake-up
        signal; the decision is read from the approval store, never from it."""
        pending = state["approval"]
        interrupt({"approval_id": pending["approval_id"], "request_digest": pending["request_digest"]})
        record = deps.approvals.get(state["tenant_id"], pending["approval_id"])
        if record is None:
            status = "missing"
        elif record.status is ApprovalStatus.PENDING and record.expires_at <= utc_now():
            status = ApprovalStatus.EXPIRED.value
        else:
            status = record.status.value
        return {
            "approval": {
                **pending,
                "status": status,
                "decided_by": record.decided_by if record else None,
                "reason": record.reason if record else None,
            }
        }

    @agent_step("executor", "executor.apply")
    def executor_apply_node(state: State, env: StepEnv) -> dict[str, Any]:
        approval = state["approval"]
        proposal = state["proposal"]
        status = approval["status"]
        if status == "denied":
            return _outcome("rejected", "approval_denied", approval.get("reason") or "approval denied")
        if status not in ("approved", "consumed"):
            return _outcome("rejected", f"approval_{status}", "the approval is not usable")
        try:
            deps.approvals.consume(
                tenant_id=env.context.tenant_id,
                approval_id=approval["approval_id"],
                invocation_id=approval["invocation_id"],
                agent_id="executor",
                tool=proposal["tool"],
                workflow_id=env.context.workflow_id,
                arguments=proposal["arguments"],
            )
        except ApprovalNotUsable as exc:
            return _outcome("rejected", "approval_not_usable", str(exc))
        write = deps.tools.execute_write(
            env.context,
            env.emitter,
            env.meter,
            agent_id="executor",
            tool=proposal["tool"],
            arguments=proposal["arguments"],
            approval_id=approval["approval_id"],
        )
        if not write.allowed or write.result is None:
            return _outcome("rejected", "write_denied", write.reason)
        read_back = deps.tools.call_read(
            env.context,
            env.emitter,
            env.meter,
            agent_id="executor",
            tool=GET_SUPPLIER,
            arguments={"supplier_id": state["request"]["supplier_id"]},
        )
        observed = read_back.result or {}
        verified = (
            read_back.allowed
            and observed.get("onboarding_status") == state["request"]["requested_status"]
            and observed.get("version") == write.result["version"]
        )
        execution = {
            "invocation_id": write.invocation_id,
            "write_result": write.result,
            "read_back": observed,
            "read_back_verified": verified,
            "deduplicated": write.deduplicated,
        }
        if not verified:
            return {
                "execution": execution,
                **_outcome("failed", "read_back_mismatch", "the write could not be verified by read-back"),
            }
        return {"execution": execution}

    @agent_step("reviewer", "reviewer")
    def reviewer_node(state: State, env: StepEnv) -> dict[str, Any]:
        read = deps.tools.call_read(
            env.context,
            env.emitter,
            env.meter,
            agent_id="reviewer",
            tool=GET_SUPPLIER,
            arguments={"supplier_id": state["request"]["supplier_id"]},
        )
        observed = read.result or {}
        verdict = deps.runner.run(
            reviewer.AGENT,
            {"request": state["request"], "observed": observed},
            meter=env.meter,
            emitter=env.emitter,
            call_key="reviewer",
        )
        checks = reviewer.required_checks(state["request"], observed, state["execution"])
        passed = verdict.verdict == "pass" and all(check.passed for check in checks)
        review = {
            "model_verdict": verdict.verdict,
            "model_checks": [check.model_dump() for check in verdict.checks],
            "required_checks": [check.model_dump() for check in checks],
            "passed": passed,
        }
        if not passed:
            return {"review": review, **_outcome("failed", "review_failed", "independent review failed")}
        status = state["request"]["requested_status"]
        return {
            "review": review,
            **_outcome("completed", "status_updated", f"Onboarding status set to {status} and verified."),
        }

    def finalize_node(state: State) -> dict[str, Any]:
        outcome = state.get("outcome") or Outcome(
            status="failed", code="no_outcome", summary="workflow ended without an outcome"
        )
        emitter = EventEmitter(deps.sink, _context(state))
        if outcome["status"] == "failed":
            emitter.emit(WorkflowFailed(error_code=outcome["code"], message=outcome["summary"]), key="final")
        else:
            emitter.emit(
                WorkflowCompleted(outcome=outcome["status"], summary=outcome["summary"]), key="final"
            )
        workflows_finished.add(1, {"status": outcome["status"], "code": outcome["code"]})
        approval = state.get("approval")
        return {
            "outcome": outcome,
            "result": {
                "outcome": outcome,
                "request": state["request"],
                "findings": state.get("findings"),
                "assessment": state.get("assessment"),
                "denied_tool_calls": state.get("denied_tool_calls", []),
                "approval": approval,
                "execution": state.get("execution"),
                "review": state.get("review"),
                "usage": state["usage"],
            },
        }

    def after(next_node: str) -> Callable[[State], str]:
        def route(state: State) -> str:
            return "finalize" if state.get("outcome") else next_node

        return route

    def after_gate(state: State) -> str:
        return "approval_gate" if state["approval"]["status"] == "pending" else "executor_apply"

    graph: StateGraph[State] = StateGraph(State)
    nodes: dict[str, Callable[[State], dict[str, Any]]] = {
        "supervisor": supervisor_node,
        "planner": planner_node,
        "researcher": researcher_node,
        "security_coordinator": security_node,
        "executor_propose": executor_propose_node,
        "approval_gate": approval_gate_node,
        "executor_apply": executor_apply_node,
        "reviewer": reviewer_node,
        "finalize": finalize_node,
    }
    for name, node in nodes.items():
        graph.add_node(name, cast(Any, node))

    graph.add_edge(START, "supervisor")
    chain = [
        ("supervisor", "planner"),
        ("planner", "researcher"),
        ("researcher", "security_coordinator"),
        ("security_coordinator", "executor_propose"),
        ("executor_propose", "approval_gate"),
        ("executor_apply", "reviewer"),
    ]
    for source, target in chain:
        graph.add_conditional_edges(source, after(target), [target, "finalize"])
    graph.add_conditional_edges("approval_gate", after_gate, ["approval_gate", "executor_apply"])
    graph.add_edge("reviewer", "finalize")
    graph.add_edge("finalize", END)
    return graph
