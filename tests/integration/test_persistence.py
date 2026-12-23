from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from enterprise_ai_contracts.events import EventContext, WorkflowStarted, build_event
from enterprise_ai_contracts.records import WorkflowBudget
from persistence import MigrationError, apply_migrations
from persistence.audit import AuditLog
from persistence.queue import DeadTask, Task, TaskQueue
from persistence.stores import IdempotencyConflict, WorkflowStore

pytestmark = pytest.mark.postgres
INPUT = {"supplier_id": "S-1001", "requested_status": "approved", "justification": "Synthetic test input."}


def new_workflow(
    db: Any,
    *,
    tenant: str = "acme",
    key: str | None = None,
    input: dict[str, Any] = INPUT,
    principal: str = "user-1",
    budget: WorkflowBudget | None = None,
) -> Any:
    return WorkflowStore(db).create(
        tenant_id=tenant,
        principal_id=principal,
        workflow_type="supplier_onboarding_review",
        input=input,
        budget=budget or WorkflowBudget(),
        idempotency_key=key or f"k-{time.monotonic_ns()}",
        request_id="req-12345678",
        trace_id=None,
        traceparent=None,
    )


def event(workflow_id: str, tenant: str = "acme") -> Any:
    context = EventContext(
        tenant_id=tenant, principal_id="user-1", request_id="req-12345678", workflow_id=workflow_id
    )
    return build_event(context, WorkflowStarted(workflow_type="x", input_digest="d"))


# --- migrations -------------------------------------------------------------


def test_migrations_are_idempotent(fresh_platform_db: Any) -> None:
    directory = Path(__file__).resolve().parents[2] / "migrations"
    assert apply_migrations(fresh_platform_db, directory) == []


def test_editing_an_applied_migration_is_detected(fresh_platform_db: Any, tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id int);", encoding="utf-8")
    assert apply_migrations(fresh_platform_db, tmp_path, table="m_test") == ["0001_a.sql"]
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id bigint);", encoding="utf-8")
    with pytest.raises(MigrationError):
        apply_migrations(fresh_platform_db, tmp_path, table="m_test")


def test_failed_migration_leaves_nothing_behind(fresh_platform_db: Any, tmp_path: Path) -> None:
    (tmp_path / "0001_ok.sql").write_text("CREATE TABLE half_done (id int);", encoding="utf-8")
    (tmp_path / "0002_bad.sql").write_text("CREATE TABLE broken (", encoding="utf-8")
    with pytest.raises(Exception):  # noqa: B017 - any database error
        apply_migrations(fresh_platform_db, tmp_path, table="m_atomic")
    with fresh_platform_db.connection() as conn:
        row = conn.execute("SELECT to_regclass('half_done') AS t").fetchone()
    assert row["t"] is None


# --- workflows --------------------------------------------------------------


def test_workflow_creation_is_idempotent_per_tenant_and_key(platform_db: Any) -> None:
    first, created = new_workflow(platform_db, key="idem-store-1")
    again, created_again = new_workflow(platform_db, key="idem-store-1")
    assert created and not created_again and again.workflow_id == first.workflow_id
    with pytest.raises(IdempotencyConflict):
        new_workflow(platform_db, key="idem-store-1", input={**INPUT, "supplier_id": "S-1002"})
    other, created_other = new_workflow(platform_db, tenant="globex", key="idem-store-1")
    assert created_other and other.workflow_id != first.workflow_id


def test_idempotency_key_is_bound_to_the_principal_and_the_budget(platform_db: Any) -> None:
    first, _ = new_workflow(platform_db, key="idem-bound-1")
    with pytest.raises(IdempotencyConflict):  # another user in the same tenant guesses the key
        new_workflow(platform_db, key="idem-bound-1", principal="user-2")
    with pytest.raises(IdempotencyConflict):
        new_workflow(platform_db, key="idem-bound-1", budget=WorkflowBudget(max_steps=50))
    again, created = new_workflow(platform_db, key="idem-bound-1")
    assert not created and again.workflow_id == first.workflow_id


def test_workflow_lookup_is_scoped_to_the_tenant(platform_db: Any) -> None:
    record, _ = new_workflow(platform_db)
    store = WorkflowStore(platform_db)
    assert store.get("acme", record.workflow_id) is not None
    assert store.get("globex", record.workflow_id) is None


# --- audit ------------------------------------------------------------------


def test_audit_chain_verifies_and_storing_the_same_event_twice_keeps_one(fresh_platform_db: Any) -> None:
    record, _ = new_workflow(fresh_platform_db)
    audit = AuditLog(fresh_platform_db)
    first = event(record.workflow_id)
    for item in (first, first, event(record.workflow_id), event(record.workflow_id)):
        audit.append(item)
    result = audit.verify_chain()
    assert result.valid and result.checked == 3
    assert audit.list_for_workflow("globex", record.workflow_id) == []
    assert len(audit.list_for_workflow("acme", record.workflow_id)) == 3


def test_audit_rows_cannot_be_updated_deleted_or_truncated(fresh_platform_db: Any) -> None:
    record, _ = new_workflow(fresh_platform_db)
    AuditLog(fresh_platform_db).append(event(record.workflow_id))
    for statement in (
        "UPDATE audit_events SET principal_id = 'someone-else'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ):
        with pytest.raises(Exception, match="append-only"), fresh_platform_db.connection() as conn:
            conn.execute(statement)


def test_tampering_behind_the_trigger_breaks_the_chain(fresh_platform_db: Any) -> None:
    record, _ = new_workflow(fresh_platform_db)
    audit = AuditLog(fresh_platform_db)
    for _ in range(4):
        audit.append(event(record.workflow_id))
    with fresh_platform_db.connection() as conn:
        conn.execute("ALTER TABLE audit_events DISABLE TRIGGER USER")
        conn.execute(
            "UPDATE audit_events SET envelope = jsonb_set(envelope, '{principal_id}', '\"intruder\"') "
            "WHERE seq = (SELECT min(seq) + 1 FROM audit_events)"
        )
    result = audit.verify_chain()
    assert not result.valid and result.checked == 1 and result.first_invalid_seq is not None


def test_concurrent_appends_keep_one_unbroken_chain(fresh_platform_db: Any) -> None:
    record, _ = new_workflow(fresh_platform_db)
    audit = AuditLog(fresh_platform_db)

    def writer() -> None:
        for _ in range(10):
            audit.append(event(record.workflow_id))

    threads = [threading.Thread(target=writer) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    result = audit.verify_chain()
    assert result.valid and result.checked == 40


# --- queue ------------------------------------------------------------------


def test_enqueue_deduplicates_and_claim_leases_one_task_per_worker(fresh_platform_db: Any) -> None:
    queue = TaskQueue(fresh_platform_db, max_attempts=3)
    first, _ = new_workflow(fresh_platform_db)
    second, _ = new_workflow(fresh_platform_db)
    assert queue.enqueue(first.workflow_id, "start", dedupe_key="a") is True
    assert queue.enqueue(first.workflow_id, "start", dedupe_key="a") is False
    queue.enqueue(second.workflow_id, "start", dedupe_key="b")
    one, two = queue.claim("w1", 30), queue.claim("w2", 30)
    assert isinstance(one, Task) and isinstance(two, Task)
    assert {one.workflow_id, two.workflow_id} == {first.workflow_id, second.workflow_id}
    assert queue.claim("w3", 30) is None
    assert queue.complete(one.task_id, "w2") is False  # only the lease owner may settle
    assert queue.complete(one.task_id, "w1") is True
    assert queue.counts() == {"done": 1, "leased": 1}


def test_lapsed_lease_is_redelivered_and_exhausted_task_is_dead_lettered(fresh_platform_db: Any) -> None:
    queue = TaskQueue(fresh_platform_db, max_attempts=2)
    record, _ = new_workflow(fresh_platform_db)
    queue.enqueue(record.workflow_id, "start", dedupe_key="lease")
    first = queue.claim("crashed-1", 1)
    assert isinstance(first, Task) and first.attempts == 1
    assert queue.claim("other", 30) is None  # still leased
    time.sleep(1.2)
    second = queue.claim("crashed-2", 1)
    assert isinstance(second, Task) and second.attempts == 2 and second.task_id == first.task_id
    assert queue.complete(first.task_id, "crashed-1") is False  # the stale owner lost the lease
    time.sleep(1.2)
    dead = queue.claim("w3", 30)
    assert isinstance(dead, DeadTask) and dead.task_id == first.task_id
    assert queue.claim("w4", 30) is None
    assert queue.counts() == {"dead": 1}


def test_released_task_waits_for_its_backoff(fresh_platform_db: Any) -> None:
    queue = TaskQueue(fresh_platform_db, max_attempts=3)
    record, _ = new_workflow(fresh_platform_db)
    queue.enqueue(record.workflow_id, "start", dedupe_key="backoff")
    task = queue.claim("w1", 30)
    assert isinstance(task, Task)
    assert queue.release(task.task_id, "w1", error="boom", delay_seconds=1.0) is True
    assert queue.claim("w1", 30) is None
    time.sleep(1.1)
    retried = queue.claim("w1", 30)
    assert isinstance(retried, Task) and retried.attempts == 2


def test_workflow_lock_is_exclusive_across_connections(fresh_platform_db: Any) -> None:
    queue = TaskQueue(fresh_platform_db)
    with queue.workflow_lock("wf-lock") as held:
        assert held is True
        with queue.workflow_lock("wf-lock") as contended:
            assert contended is False
        with queue.workflow_lock("wf-other") as unrelated:
            assert unrelated is True
    with queue.workflow_lock("wf-lock") as reacquired:
        assert reacquired is True
