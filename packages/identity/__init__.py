"""Principal resolution from verified bearer tokens.

The gateway trusts nothing about the caller except what a verified token
asserts. Tenant, roles and principal type come from signed claims only; values
in request bodies, query strings or custom headers are never consulted.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

import jwt
from pydantic import ValidationError

from enterprise_ai_contracts.records import Principal, PrincipalType

ROLE_WORKFLOW_SUBMIT = "workflow.submit"
ROLE_WORKFLOW_READ = "workflow.read"
ROLE_APPROVAL_DECIDE = "approval.decide"
ROLE_AUDIT_READ = "audit.read"
# Platform-wide operations. Not a tenant role: it must not be issued to tenant users.
ROLE_PLATFORM_AUDIT = "platform.audit"

MIN_HMAC_KEY_BYTES = 32
_REQUIRED_CLAIMS = ["sub", "exp", "iat", "iss", "aud", "tenant"]


class AuthenticationError(Exception):
    """The bearer token is missing, malformed, expired or not trusted."""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> Principal: ...


def principal_from_claims(claims: dict[str, Any]) -> Principal:
    roles = claims.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise AuthenticationError("roles claim must be a list of strings")
    try:
        return Principal(
            principal_id=claims["sub"],
            tenant_id=claims["tenant"],
            principal_type=PrincipalType(claims.get("principal_type", "user")),
            roles=frozenset(roles),
        )
    except (ValidationError, ValueError, KeyError) as exc:
        raise AuthenticationError("token claims do not describe a valid principal") from exc


class Hs256TokenVerifier:
    """Shared-secret verifier for the local profile and tests.

    Not suitable for production: any holder of the secret can mint tokens.
    """

    def __init__(self, secret: str, *, issuer: str, audience: str) -> None:
        if len(secret.encode("utf-8")) < MIN_HMAC_KEY_BYTES:
            raise ValueError(f"HS256 secret must be at least {MIN_HMAC_KEY_BYTES} bytes")
        self._secret = secret
        self._issuer = issuer
        self._audience = audience

    def verify(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("token verification failed") from exc
        return principal_from_claims(claims)


class JwksTokenVerifier:
    """Verifier for tokens issued by an external OIDC provider.

    ``key_resolver`` maps a compact token to its verification key. By default
    keys are fetched from the provider's JWKS endpoint and cached.
    """

    ALGORITHMS = ("RS256", "ES256")

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str | None = None,
        key_resolver: Callable[[str], Any] | None = None,
    ) -> None:
        if key_resolver is None:
            if not jwks_url:
                raise ValueError("jwks_url or key_resolver is required")
            client = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=300)

            def resolve(token: str) -> Any:
                return client.get_signing_key_from_jwt(token).key

            key_resolver = resolve
        self._resolve = key_resolver
        self._issuer = issuer
        self._audience = audience

    def verify(self, token: str) -> Principal:
        try:
            key = self._resolve(token)
            claims = jwt.decode(
                token,
                key,
                algorithms=list(self.ALGORITHMS),
                issuer=self._issuer,
                audience=self._audience,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("token verification failed") from exc
        return principal_from_claims(claims)


def mint_local_token(
    secret: str,
    principal: Principal,
    *,
    issuer: str,
    audience: str,
    ttl_seconds: int = 3600,
    now: float | None = None,
) -> str:
    """Mint an HS256 token for the local profile. Never used in production."""
    issued = int(now if now is not None else time.time())
    claims = {
        "sub": principal.principal_id,
        "tenant": principal.tenant_id,
        "principal_type": principal.principal_type.value,
        "roles": sorted(principal.roles),
        "iss": issuer,
        "aud": audience,
        "iat": issued,
        "exp": issued + ttl_seconds,
    }
    return jwt.encode(claims, secret, algorithm="HS256")
