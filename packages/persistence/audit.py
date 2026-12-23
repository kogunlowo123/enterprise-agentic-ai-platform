"""Append-only audit trail with a hash chain.

Each row stores the hash of the previous row, so removing or editing a row
breaks every hash after it. The database additionally rejects UPDATE, DELETE
and TRUNCATE on the table. This makes tampering by the application role
detectable; it does not protect against a database superuser, which is why the
production profile forwards events to external write-once storage.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from enterprise_ai_contracts.canonical import canonical_json
from enterprise_ai_contracts.events import EventEnvelope, validate_event
from persistence import Database

GENESIS_HASH = "0" * 64
_CHAIN_LOCK_KEY = 0x45414950_0002


def chain_hash(prev_hash: str, envelope: dict[str, object]) -> str:
    return hashlib.sha256(f"{prev_hash}{canonical_json(envelope)}".encode()).hexdigest()


@dataclass(frozen=True)
class ChainVerification:
    valid: bool
    checked: int
    first_invalid_seq: int | None = None


class AuditLog:
    def __init__(self, db: Database) -> None:
        self._db = db

    def append(self, event: EventEnvelope) -> None:
        envelope = event.model_dump(mode="json")
        with self._db.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_CHAIN_LOCK_KEY,))
            last = conn.execute("SELECT hash FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = last["hash"] if last else GENESIS_HASH
            conn.execute(
                """
                INSERT INTO audit_events (event_id, event_type, tenant_id, workflow_id, principal_id,
                    agent_id, request_id, trace_id, occurred_at, envelope, prev_hash, hash)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                """,
                (
                    event.event_id,
                    event.event_type.value,
                    event.tenant_id,
                    event.workflow_id,
                    event.principal_id,
                    event.agent_id,
                    event.request_id,
                    event.trace_id,
                    event.occurred_at,
                    Jsonb(envelope),
                    prev_hash,
                    chain_hash(prev_hash, envelope),
                ),
            )

    def list_for_workflow(
        self, tenant_id: str, workflow_id: str, *, after_seq: int = 0, limit: int = 100
    ) -> list[tuple[int, EventEnvelope]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                """
                SELECT seq, envelope FROM audit_events
                WHERE tenant_id = %s AND workflow_id = %s AND seq > %s
                ORDER BY seq LIMIT %s
                """,
                (tenant_id, workflow_id, after_seq, limit),
            ).fetchall()
        return [(row["seq"], validate_event(row["envelope"])) for row in rows]

    def verify_chain(self) -> ChainVerification:
        prev_hash = GENESIS_HASH
        checked = 0
        with self._db.connection() as conn:
            rows = conn.execute("SELECT seq, envelope, prev_hash, hash FROM audit_events ORDER BY seq")
            for row in rows:
                expected = chain_hash(prev_hash, row["envelope"])
                if row["prev_hash"] != prev_hash or row["hash"] != expected:
                    return ChainVerification(False, checked, row["seq"])
                prev_hash = row["hash"]
                checked += 1
        return ChainVerification(True, checked)
