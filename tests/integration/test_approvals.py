from __future__ import annotations

import threading
from typing import Any

import pytest

from approvals import (
    ApprovalDigestMismatch,
    ApprovalExpired,
    ApprovalForbidden,
    ApprovalNotFound,
    ApprovalNotPending,
    ApprovalNotUsable,
    ApprovalService,
)
from enterprise_ai_contracts.records import ApprovalStatus
from persistence.stores import ApprovalStore
from tests.conftest import PERSONAS
from tests.integration.test_persistence import new_workflow

pytestmark = pytest.mark.postgres
ARGS = {"supplier_id": "S-1001", "status": "approved", "reason": "Reviewed."}
APPROVER = PERSONAS["approver"]


@pytest.fixture
def service(platform_db: Any) -> ApprovalService:
    return ApprovalService(ApprovalStore(platform_db), ttl_seconds=600)


def request(service: ApprovalService, db: Any, **overrides: Any) -> Any:
    workflow, _ = new_workflow(db)
    params = {
        "tenant_id": "acme",
        "workflow_id": workflow.workflow_id,
        "invocation_id": f"inv-{workflow.workflow_id}",
        "requested_by": "user-requester",
        "agent_id": "executor",
        "tool": "supplier_directory_set_onboarding_status",
        "arguments": ARGS,
    }
    params.update(overrides)
    record, _created = service.request(**params)
    return record


def consume(service: ApprovalService, record: Any, **overrides: Any) -> Any:
    params = {
        "tenant_id": record.tenant_id,
        "approval_id": record.approval_id,
        "invocation_id": record.invocation_id,
        "agent_id": record.agent_id,
        "tool": record.tool,
        "workflow_id": record.workflow_id,
        "arguments": record.arguments,
    }
    params.update(overrides)
    return service.consume(**params)


def approve(service: ApprovalService, record: Any) -> Any:
    return service.decide(
        record.approval_id, APPROVER, approve=True, presented_digest=record.request_digest, reason="ok"
    )


def test_request_is_idempotent_per_invocation(service: ApprovalService, platform_db: Any) -> None:
    first = request(service, platform_db)
    again, created = service.request(
        tenant_id="acme",
        workflow_id=first.workflow_id,
        invocation_id=first.invocation_id,
        requested_by="user-requester",
        agent_id="executor",
        tool=first.tool,
        arguments=ARGS,
    )
    assert not created and again.approval_id == first.approval_id


def test_approve_then_consume_once(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db)
    decided = approve(service, record)
    assert decided.status is ApprovalStatus.APPROVED and decided.decided_by == APPROVER.principal_id
    assert consume(service, record).status is ApprovalStatus.CONSUMED
    # The same invocation may finish after a crash; nothing else may reuse it.
    assert consume(service, record).status is ApprovalStatus.CONSUMED
    with pytest.raises(ApprovalNotUsable):
        consume(service, record, invocation_id="inv-another")
    with pytest.raises(ApprovalNotUsable):
        consume(service, record, arguments={**ARGS, "supplier_id": "S-2001"})


def test_decision_requires_the_exact_request_digest(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db)
    with pytest.raises(ApprovalDigestMismatch):
        service.decide(record.approval_id, APPROVER, approve=True, presented_digest="0" * 64, reason="ok")
    assert service.get("acme", record.approval_id).status is ApprovalStatus.PENDING  # type: ignore[union-attr]


def test_requester_cannot_approve_their_own_request(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db, requested_by=PERSONAS["requester-approver"].principal_id)
    with pytest.raises(ApprovalForbidden, match="own request"):
        service.decide(
            record.approval_id,
            PERSONAS["requester-approver"],
            approve=True,
            presented_digest=record.request_digest,
            reason="ok",
        )


def test_role_and_tenant_are_enforced(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db)
    with pytest.raises(ApprovalForbidden):
        service.decide(
            record.approval_id,
            PERSONAS["reader"],
            approve=True,
            presented_digest=record.request_digest,
            reason="ok",
        )
    with pytest.raises(ApprovalNotFound):
        service.decide(
            record.approval_id,
            PERSONAS["other-tenant"],
            approve=True,
            presented_digest=record.request_digest,
            reason="ok",
        )
    assert service.get("globex", record.approval_id) is None


def test_decision_is_final(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db)
    service.decide(
        record.approval_id, APPROVER, approve=False, presented_digest=record.request_digest, reason="no"
    )
    with pytest.raises(ApprovalNotPending):
        approve(service, record)
    with pytest.raises(ApprovalNotUsable):
        consume(service, record)


def test_unapproved_and_expired_approvals_cannot_be_consumed(
    service: ApprovalService, platform_db: Any
) -> None:
    pending = request(service, platform_db)
    with pytest.raises(ApprovalNotUsable):
        consume(service, pending)

    expired = request(service, platform_db)
    with platform_db.connection() as conn:
        conn.execute(
            "UPDATE approvals SET expires_at = now() - interval '1 second' WHERE approval_id::text = %s",
            (expired.approval_id,),
        )
    with pytest.raises(ApprovalExpired):
        approve(service, expired)

    lapsed = request(service, platform_db)
    approve(service, lapsed)
    with platform_db.connection() as conn:
        conn.execute(
            "UPDATE approvals SET expires_at = now() - interval '1 second' WHERE approval_id::text = %s",
            (lapsed.approval_id,),
        )
    with pytest.raises(ApprovalNotUsable):
        consume(service, lapsed)


def test_only_one_of_many_concurrent_decisions_wins(service: ApprovalService, platform_db: Any) -> None:
    record = request(service, platform_db)
    outcomes: list[str] = []
    barrier = threading.Barrier(6)

    def decide(index: int) -> None:
        barrier.wait()
        try:
            service.decide(
                record.approval_id,
                APPROVER,
                approve=index % 2 == 0,
                presented_digest=record.request_digest,
                reason="race",
            )
            outcomes.append("won")
        except ApprovalNotPending:
            outcomes.append("lost")

    threads = [threading.Thread(target=decide, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["lost"] * 5 + ["won"]


def test_only_one_of_many_concurrent_consumers_of_different_invocations_wins(
    service: ApprovalService, platform_db: Any
) -> None:
    record = request(service, platform_db)
    approve(service, record)
    store = ApprovalStore(platform_db)
    results: list[bool] = []
    barrier = threading.Barrier(5)

    def spend() -> None:
        barrier.wait()
        results.append(
            store.consume(
                "acme",
                record.approval_id,
                invocation_id=record.invocation_id,
                request_digest=record.request_digest,
            )
            is not None
        )

    threads = [threading.Thread(target=spend) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(True) == 1
