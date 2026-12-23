"""Single-use tool grants.

After the platform authorises a call it mints a short-lived signed grant bound
to the tenant, agent, tool, exact arguments and idempotency key. The tool
server executes nothing without one, and checks the binding itself, so a
compromised or confused agent process cannot reuse a grant for another tool,
other arguments or another tenant.

The local profile signs with a shared HS256 key. Production deployments should
sign with an asymmetric key held only by the platform so the tool server can
verify but not mint.
"""

from __future__ import annotations

import time
from typing import Any

import jwt
from pydantic import ValidationError

from enterprise_ai_contracts.canonical import digest, new_id
from enterprise_ai_contracts.records import ToolCapability, ToolGrantClaims

MIN_KEY_BYTES = 32


class GrantError(Exception):
    """The grant is missing, invalid, expired or does not match the call."""


def _check_key(key: str) -> str:
    if len(key.encode("utf-8")) < MIN_KEY_BYTES:
        raise ValueError(f"grant signing key must be at least {MIN_KEY_BYTES} bytes")
    return key


class GrantSigner:
    def __init__(self, key: str, *, issuer: str, audience: str, ttl_seconds: int) -> None:
        self._key = _check_key(key)
        self._issuer = issuer
        self._audience = audience
        self._ttl = ttl_seconds

    def mint(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        workflow_id: str,
        agent_id: str,
        invocation_id: str,
        tool: str,
        capability: ToolCapability,
        arguments: dict[str, Any],
        idempotency_key: str,
        approval_id: str | None = None,
        now: float | None = None,
    ) -> str:
        issued = int(now if now is not None else time.time())
        claims = ToolGrantClaims(
            iss=self._issuer,
            aud=self._audience,
            sub=agent_id,
            tenant_id=tenant_id,
            principal_id=principal_id,
            workflow_id=workflow_id,
            invocation_id=invocation_id,
            tool=tool,
            capability=capability,
            arguments_digest=digest(arguments),
            idempotency_key=idempotency_key,
            approval_id=approval_id,
            iat=issued,
            exp=issued + self._ttl,
            jti=new_id(),
        )
        return jwt.encode(claims.model_dump(mode="json"), self._key, algorithm="HS256")


class GrantVerifier:
    def __init__(self, key: str, *, issuer: str, audience: str) -> None:
        self._key = _check_key(key)
        self._issuer = issuer
        self._audience = audience

    def verify(
        self,
        token: str,
        *,
        tool: str,
        capability: ToolCapability,
        arguments: dict[str, Any],
    ) -> ToolGrantClaims:
        try:
            raw = jwt.decode(
                token,
                self._key,
                algorithms=["HS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "jti"]},
            )
            claims = ToolGrantClaims.model_validate(raw)
        except (jwt.PyJWTError, ValidationError) as exc:
            raise GrantError("grant verification failed") from exc
        if claims.tool != tool:
            raise GrantError("grant was issued for a different tool")
        if claims.capability is not capability:
            raise GrantError("grant capability does not match the tool")
        if claims.arguments_digest != digest(arguments):
            raise GrantError("grant was issued for different arguments")
        if capability is ToolCapability.WRITE and not claims.approval_id:
            raise GrantError("write grant carries no approval reference")
        return claims
