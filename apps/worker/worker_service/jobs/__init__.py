"""Periodic maintenance jobs."""

from __future__ import annotations

import logging

from orchestration.bootstrap import Platform
from orchestration.decisions import record_decision

logger = logging.getLogger(__name__)


def expire_approvals(platform: Platform) -> int:
    """Expire approvals past their deadline and wake the workflows waiting on them."""
    expired = platform.approval_store.expire_due()
    for approval in expired:
        platform.queue.enqueue(approval.workflow_id, "resume", dedupe_key=f"expiry:{approval.approval_id}")
        logger.info(
            "approval expired",
            extra={"approval_id": approval.approval_id, "workflow_id": approval.workflow_id},
        )
    return len(expired)


def resume_decided_approvals(platform: Platform, grace_seconds: float = 10.0) -> int:
    """Repair decisions that were committed without their event or resume task.

    The API writes both right after a decision. If it stops in between, the
    decision is final but nothing wakes the workflow; this job finishes the
    hand-off. Returns the number of workflows it queued.
    """
    queued = 0
    for approval in platform.approval_store.decided_without_resume(grace_seconds):
        added = record_decision(
            platform, approval, request_id=f"reconcile-{approval.approval_id}", trace_id=None
        )
        if not added:
            # The original task already ran and the workflow still waits: queue it once more.
            added = platform.queue.enqueue(
                approval.workflow_id, "resume", dedupe_key=f"reconcile:{approval.approval_id}"
            )
        if added:
            queued += 1
            logger.warning(
                "resumed a decided approval that had no task",
                extra={"approval_id": approval.approval_id, "workflow_id": approval.workflow_id},
            )
    return queued
