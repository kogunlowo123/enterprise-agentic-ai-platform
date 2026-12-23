"""Durable task queue on PostgreSQL.

Delivery is at-least-once. A worker claims a task under a time-limited lease;
if it dies, the lease lapses and another worker claims the task again. Handlers
must therefore be idempotent, which the orchestration layer guarantees through
checkpoints and tool idempotency keys. A task that fails ``max_attempts`` times
moves to ``dead`` and is never retried automatically.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from psycopg.types.json import Jsonb

from enterprise_ai_contracts.canonical import new_id
from persistence import Database, Row

TaskKind = Literal["start", "resume"]


@dataclass(frozen=True)
class Task:
    task_id: str
    workflow_id: str
    kind: TaskKind
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


@dataclass(frozen=True)
class DeadTask:
    task_id: str
    workflow_id: str
    last_error: str | None


def _task(row: Row) -> Task:
    return Task(
        task_id=str(row["task_id"]),
        workflow_id=str(row["workflow_id"]),
        kind=row["kind"],
        payload=row["payload"],
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
    )


class TaskQueue:
    def __init__(self, db: Database, *, max_attempts: int = 3) -> None:
        self._db = db
        self._max_attempts = max_attempts

    def enqueue(
        self, workflow_id: str, kind: TaskKind, *, dedupe_key: str, payload: dict[str, Any] | None = None
    ) -> bool:
        """Add a task. Returns ``False`` if ``dedupe_key`` was already enqueued."""
        with self._db.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO tasks (task_id, workflow_id, kind, dedupe_key, payload, status, max_attempts)
                VALUES (%s, %s, %s, %s, %s, 'queued', %s)
                ON CONFLICT (dedupe_key) DO NOTHING
                RETURNING task_id
                """,
                (new_id(), workflow_id, kind, dedupe_key, Jsonb(payload or {}), self._max_attempts),
            ).fetchone()
        return row is not None

    def claim(self, owner: str, lease_seconds: int) -> Task | DeadTask | None:
        """Claim the oldest runnable task, or dead-letter one that is out of attempts."""
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE (status = 'queued' AND available_at <= now())
                   OR (status = 'leased' AND lease_expires_at <= now())
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            if row["attempts"] >= row["max_attempts"]:
                conn.execute(
                    "UPDATE tasks SET status = 'dead', lease_owner = NULL, updated_at = now() "
                    "WHERE task_id = %s",
                    (row["task_id"],),
                )
                return DeadTask(str(row["task_id"]), str(row["workflow_id"]), row["last_error"])
            claimed = conn.execute(
                """
                UPDATE tasks SET status = 'leased', attempts = attempts + 1, lease_owner = %s,
                    lease_expires_at = now() + make_interval(secs => %s), updated_at = now()
                WHERE task_id = %s RETURNING *
                """,
                (owner, lease_seconds, row["task_id"]),
            ).fetchone()
        assert claimed is not None
        return _task(claimed)

    def complete(self, task_id: str, owner: str) -> bool:
        with self._db.connection() as conn:
            cursor = conn.execute(
                "UPDATE tasks SET status = 'done', lease_owner = NULL, updated_at = now() "
                "WHERE task_id::text = %s AND lease_owner = %s AND status = 'leased'",
                (task_id, owner),
            )
        return cursor.rowcount == 1

    def release(self, task_id: str, owner: str, *, error: str | None, delay_seconds: float) -> bool:
        """Return a task to the queue after a failure or when it cannot run yet."""
        with self._db.connection() as conn:
            cursor = conn.execute(
                """
                UPDATE tasks SET status = 'queued', lease_owner = NULL, lease_expires_at = NULL,
                    last_error = COALESCE(%s, last_error),
                    available_at = now() + make_interval(secs => %s), updated_at = now()
                WHERE task_id::text = %s AND lease_owner = %s AND status = 'leased'
                """,
                (error, delay_seconds, task_id, owner),
            )
        return cursor.rowcount == 1

    def refund_attempt(self, task_id: str) -> None:
        """Undo the attempt count for a claim that never ran the handler."""
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE tasks SET attempts = GREATEST(attempts - 1, 0) WHERE task_id::text = %s",
                (task_id,),
            )

    def counts(self) -> dict[str, int]:
        with self._db.connection() as conn:
            rows = conn.execute("SELECT status, count(*) AS n FROM tasks GROUP BY status").fetchall()
        return {row["status"]: row["n"] for row in rows}

    @contextmanager
    def workflow_lock(self, workflow_id: str) -> Iterator[bool]:
        """Session-level advisory lock so one workflow never runs on two workers.

        Yields ``False`` without blocking when another worker holds the lock.
        The lock is released when the connection is returned or lost.
        """
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS locked", (workflow_id,)
            ).fetchone()
            locked = bool(row and row["locked"])
            try:
                yield locked
            finally:
                if locked:
                    conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (workflow_id,))
