"""API application factory and entry point: ``python -m api_service.main``."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from api_service.errors import ApiError, error_response, request_id_of
from api_service.middleware import RequestContextMiddleware
from api_service.middleware.rate_limit import RateLimiter
from api_service.routes import approvals, audit, health, workflows
from enterprise_ai_contracts import CONTRACT_VERSION
from enterprise_ai_contracts.errors import ErrorCode, ErrorDetail, ErrorEnvelope
from identity import Hs256TokenVerifier, JwksTokenVerifier, TokenVerifier
from orchestration.bootstrap import Platform, build_platform
from platform_config import Settings, get_settings
from telemetry import configure_logging, configure_tracing

logger = logging.getLogger("api_service.main")

_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorEnvelope} for status in (401, 403, 404, 409, 413, 422, 429, 500)
}


def build_verifier(settings: Settings) -> TokenVerifier:
    if settings.auth_mode == "jwks":
        return JwksTokenVerifier(
            issuer=settings.auth_issuer, audience=settings.auth_audience, jwks_url=settings.auth_jwks_url
        )
    if settings.environment == "production":
        raise RuntimeError("auth_mode=hs256 is not permitted when environment=production")
    if settings.auth_hs256_secret is None:
        raise RuntimeError("EAIP_AUTH_HS256_SECRET is required when auth_mode=hs256")
    return Hs256TokenVerifier(
        settings.auth_hs256_secret.get_secret_value(),
        issuer=settings.auth_issuer,
        audience=settings.auth_audience,
    )


def build_app(settings: Settings) -> FastAPI:
    """Routes, middleware and error handling, with no backing services attached.

    Used on its own to generate the OpenAPI document.
    """
    app = FastAPI(
        title="Enterprise Agentic AI Platform API",
        version=CONTRACT_VERSION,
        description="Submit policy-controlled agent workflows, decide approvals and read the audit trail.",
        responses=_ERROR_RESPONSES,
    )
    app.state.rate_limiter = RateLimiter(settings.rate_limit_requests, settings.rate_limit_window_seconds)
    app.add_middleware(RequestContextMiddleware, max_request_bytes=settings.max_request_bytes)

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(
            request_id_of(request), exc.code, exc.message, details=exc.details, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            ErrorDetail(field=".".join(str(part) for part in error["loc"]), issue=error["msg"])
            for error in exc.errors()
        ]
        return error_response(
            request_id_of(request), ErrorCode.VALIDATION_FAILED, "request validation failed", details=details
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        codes = {400: ErrorCode.VALIDATION_FAILED, 404: ErrorCode.NOT_FOUND, 405: ErrorCode.NOT_FOUND}
        messages = {
            ErrorCode.VALIDATION_FAILED: "request body could not be parsed",
            ErrorCode.NOT_FOUND: "resource not found",
        }
        code = codes.get(exc.status_code, ErrorCode.INTERNAL)
        message = messages.get(code, "request could not be processed")
        return error_response(request_id_of(request), code, message)

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", extra={"request_id": request_id_of(request)})
        return error_response(request_id_of(request), ErrorCode.INTERNAL, "internal error")

    app.include_router(health.router)
    app.include_router(workflows.router)
    app.include_router(approvals.router)
    app.include_router(audit.router)
    return app


def create_app(platform: Platform, verifier: TokenVerifier, *, owns_platform: bool = False) -> FastAPI:
    app = build_app(platform.settings)
    app.state.platform = platform
    app.state.verifier = verifier

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        if owns_platform:
            platform.close()

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    configure_logging()
    settings = get_settings()
    configure_tracing("agentic-api", otlp_endpoint=settings.otel_exporter_otlp_endpoint)
    app = create_app(build_platform(settings), build_verifier(settings), owns_platform=True)
    uvicorn.run(app, host=settings.api_host, port=settings.api_port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
