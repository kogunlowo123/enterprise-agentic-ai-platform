"""Workflow engine: drives the compiled graph on a durable checkpointer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.records import WorkflowRecord, WorkflowStatus
from orchestration.supplier_onboarding import WORKFLOW_TYPE, WorkflowDeps, build_graph, initial_state
from telemetry import span

_TERMINAL = {
    "completed": WorkflowStatus.COMPLETED,
    "rejected": WorkflowStatus.REJECTED,
    "failed": WorkflowStatus.FAILED,
}


@dataclass(frozen=True)
class RunResult:
    status: WorkflowStatus
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    pending_approval_id: str | None = None


class WorkflowEngine:
    def __init__(self, deps: WorkflowDeps, checkpointer: BaseCheckpointSaver[Any]) -> None:
        self._graph = build_graph(deps).compile(checkpointer=checkpointer)

    @staticmethod
    def _config(workflow_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": workflow_id}}

    def run(self, record: WorkflowRecord, kind: Literal["start", "resume"]) -> RunResult:
        """Advance a workflow as far as it can go.

        Safe to call repeatedly: it starts a new thread, continues one that was
        cut short, or wakes one that is waiting, according to checkpoint state.
        """
        if record.workflow_type != WORKFLOW_TYPE:
            return RunResult(
                WorkflowStatus.FAILED,
                error={"code": "unsupported_workflow_type", "message": record.workflow_type},
            )
        config = self._config(record.workflow_id)
        with span(
            "workflow.run",
            {
                attrs.WORKFLOW_ID: record.workflow_id,
                attrs.WORKFLOW_TYPE: record.workflow_type,
                attrs.TENANT_ID: record.tenant_id,
                attrs.REQUEST_ID: record.request_id,
            },
        ):
            snapshot = self._graph.get_state(config)
            interrupts = [item for task in snapshot.tasks for item in task.interrupts]
            if snapshot.created_at is None:
                self._graph.invoke(initial_state(record), config)
            elif interrupts:
                if kind == "resume":
                    self._graph.invoke(Command(resume={"wake": True}), config)
            elif snapshot.next:
                self._graph.invoke(None, config)
            return self.status(record.workflow_id)

    def status(self, workflow_id: str) -> RunResult:
        config = self._config(workflow_id)
        snapshot = self._graph.get_state(config)
        interrupts = [item for task in snapshot.tasks for item in task.interrupts]
        if interrupts:
            value = interrupts[0].value
            approval_id = value.get("approval_id") if isinstance(value, dict) else None
            return RunResult(WorkflowStatus.AWAITING_APPROVAL, pending_approval_id=approval_id)
        if snapshot.next:
            return RunResult(WorkflowStatus.RUNNING)
        values = snapshot.values
        outcome = values.get("outcome")
        if not outcome:
            return RunResult(WorkflowStatus.RUNNING)
        status = _TERMINAL[outcome["status"]]
        if status is WorkflowStatus.FAILED:
            return RunResult(
                status,
                result=values.get("result"),
                error={"code": outcome["code"], "message": outcome["summary"]},
            )
        return RunResult(status, result=values.get("result"))

    def history(self, workflow_id: str) -> list[dict[str, Any]]:
        """Checkpoint timeline, oldest first. Identifiers and step names only."""
        config = self._config(workflow_id)
        entries = []
        for snapshot in self._graph.get_state_history(config):
            metadata = snapshot.metadata or {}
            entries.append(
                {
                    "checkpoint_id": snapshot.config["configurable"].get("checkpoint_id"),
                    "created_at": snapshot.created_at,
                    "step": metadata.get("step"),
                    "next": list(snapshot.next),
                    "awaiting_approval": any(task.interrupts for task in snapshot.tasks),
                    "outcome": (snapshot.values.get("outcome") or {}).get("code"),
                }
            )
        entries.reverse()
        return entries
