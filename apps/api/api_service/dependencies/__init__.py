"""Request dependencies: platform access, authentication, role checks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from opentelemetry import trace

from api_service.errors import ApiError
from api_service.middleware.rate_limit import RateLimiter
from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.errors import ErrorCode
from enterprise_ai_contracts.records import Principal
from identity import AuthenticationError, TokenVerifier
from orchestration.bootstrap import Platform


def get_platform(request: Request) -> Platform:
    platform: Platform = request.app.state.platform
    return platform


def get_principal(request: Request) -> Principal:
    """Resolve the caller from the bearer token, then apply the rate limit."""
    verifier: TokenVerifier = request.app.state.verifier
    limiter: RateLimiter = request.app.state.rate_limiter
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(ErrorCode.UNAUTHENTICATED, "a bearer token is required")
    try:
        principal = verifier.verify(token)
    except AuthenticationError as exc:
        raise ApiError(ErrorCode.UNAUTHENTICATED, "the bearer token is not valid") from exc
    retry_after = limiter.check(f"{principal.tenant_id}:{principal.principal_id}")
    if retry_after is not None:
        raise ApiError(
            ErrorCode.RATE_LIMITED, "rate limit exceeded", headers={"Retry-After": str(retry_after)}
        )
    current = trace.get_current_span()
    current.set_attribute(attrs.TENANT_ID, principal.tenant_id)
    current.set_attribute(attrs.PRINCIPAL_ID, principal.principal_id)
    request.state.principal = principal
    return principal


def require_role(role: str) -> Callable[[Principal], Principal]:
    def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if role not in principal.roles:
            raise ApiError(ErrorCode.FORBIDDEN, f"role {role!r} is required")
        return principal

    return dependency


PlatformDep = Annotated[Platform, Depends(get_platform)]
