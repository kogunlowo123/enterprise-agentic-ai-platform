"""Supplier directory data access. Every statement is scoped by tenant."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from persistence import Database


class IdempotencyMismatch(Exception):
    """The idempotency key was already used for a different call."""


class SupplierNotFound(Exception):
    pass


def _supplier(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "found": True,
        "supplier_id": row["supplier_id"],
        "name": row["name"],
        "country": row["country"],
        "onboarding_status": row["onboarding_status"],
        "risk_notes": row["risk_notes"],
        "version": row["version"],
    }


class SupplierStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get_supplier(self, tenant_id: str, supplier_id: str) -> dict[str, Any]:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM suppliers WHERE tenant_id = %s AND supplier_id = %s",
                (tenant_id, supplier_id),
            ).fetchone()
        return _supplier(row) if row else {"found": False, "supplier_id": supplier_id}

    def screen_supplier(self, tenant_id: str, supplier_id: str) -> dict[str, Any]:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT list_hit, list_name FROM screening_results WHERE tenant_id = %s AND supplier_id = %s",
                (tenant_id, supplier_id),
            ).fetchone()
        if row is None:
            return {"supplier_id": supplier_id, "screened": False, "list_hit": False, "list_name": None}
        return {
            "supplier_id": supplier_id,
            "screened": True,
            "list_hit": row["list_hit"],
            "list_name": row["list_name"],
        }

    def export_all(self, tenant_id: str) -> dict[str, Any]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM suppliers WHERE tenant_id = %s ORDER BY supplier_id", (tenant_id,)
            ).fetchall()
        return {"suppliers": [_supplier(row) for row in rows]}

    def set_onboarding_status(
        self,
        tenant_id: str,
        supplier_id: str,
        status: str,
        *,
        tool: str,
        idempotency_key: str,
        arguments_digest: str,
        invocation_id: str,
        approval_id: str,
    ) -> dict[str, Any]:
        """Apply the change once per idempotency key, in one transaction."""
        with self._db.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (idempotency_key,))
            prior = conn.execute(
                "SELECT tenant_id, arguments_digest, result FROM write_ledger WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            if prior is not None:
                if prior["tenant_id"] != tenant_id or prior["arguments_digest"] != arguments_digest:
                    raise IdempotencyMismatch("idempotency key was used for a different call")
                return {**prior["result"], "deduplicated": True}
            row = conn.execute(
                """
                UPDATE suppliers SET onboarding_status = %s, version = version + 1, updated_at = now()
                WHERE tenant_id = %s AND supplier_id = %s
                RETURNING supplier_id, onboarding_status, version
                """,
                (status, tenant_id, supplier_id),
            ).fetchone()
            if row is None:
                raise SupplierNotFound(supplier_id)
            result = {
                "supplier_id": row["supplier_id"],
                "onboarding_status": row["onboarding_status"],
                "version": row["version"],
            }
            conn.execute(
                """
                INSERT INTO write_ledger (idempotency_key, tenant_id, tool, arguments_digest,
                    invocation_id, approval_id, result)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    idempotency_key,
                    tenant_id,
                    tool,
                    arguments_digest,
                    invocation_id,
                    approval_id,
                    Jsonb(result),
                ),
            )
        return {**result, "deduplicated": False}

    def log_access(
        self,
        *,
        tool: str,
        allowed: bool,
        reason: str,
        tenant_id: str | None = None,
        agent_id: str | None = None,
        invocation_id: str | None = None,
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                """
                INSERT INTO tool_access_log (tool, decision, reason, tenant_id, agent_id, invocation_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (tool, "allowed" if allowed else "refused", reason, tenant_id, agent_id, invocation_id),
            )

    def consume_grant(self, jti: str, expires_at_epoch: int) -> bool:
        """Record a grant id as used. Returns ``False`` if it was used before."""
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM used_grants WHERE expires_at < now() - interval '5 minutes'")
            row = conn.execute(
                """
                INSERT INTO used_grants (jti, expires_at) VALUES (%s, to_timestamp(%s))
                ON CONFLICT (jti) DO NOTHING
                RETURNING jti
                """,
                (jti, expires_at_epoch),
            ).fetchone()
        return row is not None

    def write_count(self, tenant_id: str, supplier_id: str) -> int:
        """Number of executed writes for a supplier. Used by tests and runbooks."""
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT count(*) AS n FROM write_ledger WHERE tenant_id = %s AND result->>'supplier_id' = %s",
                (tenant_id, supplier_id),
            ).fetchone()
        return int(row["n"]) if row else 0
