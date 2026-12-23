"""Queue consumer: claim, run under a per-workflow lock, settle."""

from __future__ import annotations

import logging
from typing import Literal

from enterprise_ai_contracts.events import EventContext, WorkflowFailed, build_event
from enterprise_ai_contracts.records import TERMINAL_STATUSES, WorkflowStatus
from orchestration.bootstrap import Platform
from persistence.queue import DeadTask, Task
from telemetry import remote_parent, tasks_dead_lettered

logger = logging.getLogger(__name__)

Disposition = Literal["idle", "done", "retry", "busy", "dead"]


class WorkflowConsumer:
    def __init__(self, platform: Platform, *, owner: str) -> None:
        self._platform = platform
        self._owner = owner

    def poll_once(self) -> Disposition:
        """Claim and process at most one task."""
        settings = self._platform.settings
        claimed = self._platform.queue.claim(self._owner, settings.worker_lease_seconds)
        if claimed is None:
            return "idle"
        if isinstance(claimed, DeadTask):
            self._dead_letter(claimed)
            return "dead"
        return self._process(claimed)

    def _process(self, task: Task) -> Disposition:
        queue = self._platform.queue
        loaded = self._platform.workflows.get_for_worker(task.workflow_id)
        if loaded is None:
            queue.complete(task.task_id, self._owner)
            return "done"
        record, traceparent = loaded
        if record.status in TERMINAL_STATUSES:
            queue.complete(task.task_id, self._owner)
            return "done"
        with queue.workflow_lock(task.workflow_id) as locked:
            if not locked:
                # Another worker is running this workflow; try again shortly
                # without spending one of the task's attempts.
                queue.refund_attempt(task.task_id)
                queue.release(task.task_id, self._owner, error=None, delay_seconds=1.0)
                return "busy"
            try:
                self._platform.workflows.set_status(task.workflow_id, WorkflowStatus.RUNNING)
                with remote_parent(traceparent):
                    result = self._platform.engine.run(record, task.kind)
            except Exception as exc:
                logger.exception(
                    "workflow task failed",
                    extra={
                        "workflow_id": task.workflow_id,
                        "task_id": task.task_id,
                        "attempt": task.attempts,
                    },
                )
                queue.release(
                    task.task_id,
                    self._owner,
                    error=f"{type(exc).__name__}: {exc}"[:500],
                    delay_seconds=min(30.0, 2.0**task.attempts),
                )
                return "retry"
            self._platform.workflows.set_status(
                task.workflow_id, result.status, result=result.result, error=result.error
            )
        queue.complete(task.task_id, self._owner)
        logger.info(
            "workflow task settled",
            extra={"workflow_id": task.workflow_id, "kind": task.kind, "status": result.status.value},
        )
        return "done"

    def _dead_letter(self, task: DeadTask) -> None:
        tasks_dead_lettered.add(1)
        loaded = self._platform.workflows.get_for_worker(task.workflow_id)
        if loaded is None:
            return
        record, _ = loaded
        if record.status in TERMINAL_STATUSES:
            return
        message = "task exhausted its retry attempts"
        self._platform.workflows.set_status(
            task.workflow_id,
            WorkflowStatus.FAILED,
            error={"code": "task_dead_lettered", "message": message, "last_error": task.last_error},
        )
        self._platform.audit.append(
            build_event(
                EventContext(
                    tenant_id=record.tenant_id,
                    principal_id=record.principal_id,
                    request_id=record.request_id,
                    trace_id=record.trace_id,
                    workflow_id=record.workflow_id,
                ),
                WorkflowFailed(error_code="task_dead_lettered", message=message),
            )
        )
        logger.error("task dead-lettered", extra={"workflow_id": task.workflow_id, "task_id": task.task_id})
