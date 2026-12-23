"""Server-side grant enforcement for every tool call."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from authorization.grants import GrantError, GrantVerifier
from enterprise_ai_contracts.records import ToolCapability, ToolGrantClaims
from mcp_tool_server.store import SupplierStore


class Unauthorized(Exception):
    """Raised with a message safe to return to the caller."""


class ToolAuthorizer:
    def __init__(self, verifier: GrantVerifier, store: SupplierStore) -> None:
        self._verifier = verifier
        self._store = store

    def authorize(
        self,
        headers: Mapping[str, str] | None,
        *,
        tool: str,
        capability: ToolCapability,
        arguments: dict[str, Any],
    ) -> ToolGrantClaims:
        value = (headers or {}).get("authorization", "")
        scheme, _, token = value.partition(" ")
        if scheme.lower() != "bearer" or not token:
            self._store.log_access(tool=tool, allowed=False, reason="no grant presented")
            raise Unauthorized("unauthorized: a tool grant is required")
        try:
            claims = self._verifier.verify(token, tool=tool, capability=capability, arguments=arguments)
        except GrantError as exc:
            self._store.log_access(tool=tool, allowed=False, reason=str(exc))
            raise Unauthorized(f"unauthorized: {exc}") from exc
        if not self._store.consume_grant(claims.jti, claims.exp):
            self._store.log_access(
                tool=tool,
                allowed=False,
                reason="grant already used",
                tenant_id=claims.tenant_id,
                agent_id=claims.sub,
                invocation_id=claims.invocation_id,
            )
            raise Unauthorized("unauthorized: grant already used")
        self._store.log_access(
            tool=tool,
            allowed=True,
            reason="grant verified",
            tenant_id=claims.tenant_id,
            agent_id=claims.sub,
            invocation_id=claims.invocation_id,
        )
        return claims
