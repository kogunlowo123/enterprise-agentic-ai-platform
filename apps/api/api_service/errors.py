"""API errors and their mapping to the shared error envelope."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from enterprise_ai_contracts.errors import ErrorBody, ErrorCode, ErrorDetail, ErrorEnvelope
from telemetry import current_trace_id

_STATUS = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.CONFLICT: 409,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.APPROVAL_EXPIRED: 409,
    ErrorCode.APPROVAL_DIGEST_MISMATCH: 409,
    ErrorCode.BUDGET_EXCEEDED: 409,
    ErrorCode.DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.INTERNAL: 500,
}


class ApiError(Exception):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: list[ErrorDetail] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers or {}


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "unknown")


def error_response(
    request_id: str,
    code: ErrorCode,
    message: str,
    *,
    details: list[ErrorDetail] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(
        error=ErrorBody(
            code=code,
            message=message,
            request_id=request_id,
            trace_id=current_trace_id(),
            details=details or [],
        )
    )
    response_headers = {"X-Request-ID": request_id, **(headers or {})}
    if code is ErrorCode.UNAUTHENTICATED:
        response_headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(envelope.model_dump(mode="json"), status_code=_STATUS[code], headers=response_headers)
