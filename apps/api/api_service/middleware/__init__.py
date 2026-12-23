"""Request context middleware: correlation, tracing, size limits.

Implemented as plain ASGI middleware so that it also covers requests rejected
before routing and never buffers response bodies.
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
import uuid
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api_service.errors import error_response
from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.errors import ErrorCode
from telemetry import remote_parent, span

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
logger = logging.getLogger("api.access")


class _BodyTooLarge(Exception):
    pass


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, *, max_request_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_request_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers = {key.decode("latin-1"): value.decode("latin-1") for key, value in scope["headers"]}
        inbound = headers.get("x-request-id", "")
        request_id = inbound if _SAFE_REQUEST_ID.match(inbound) else str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.monotonic()
        status: dict[str, Any] = {"code": 500, "started": False, "too_large": False}

        async def send_wrapper(message: Message) -> None:
            if status["too_large"] and not status["started"]:
                return  # discard whatever the application tried to send for the oversized request
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                status["started"] = True
                raw = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                raw.append((b"x-request-id", request_id.encode("latin-1")))
                raw.append((b"x-content-type-options", b"nosniff"))
                raw.append((b"cache-control", b"no-store"))
                message = {**message, "headers": raw}
            await send(message)

        received = 0

        async def receive_wrapper() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max_bytes:
                    status["too_large"] = True
                    raise _BodyTooLarge
            return message

        with (
            remote_parent(headers.get("traceparent")),
            span(f"{scope['method']} {scope['path']}", {attrs.REQUEST_ID: request_id}),
        ):
            try:
                declared = headers.get("content-length")
                if declared is not None and (not declared.isdigit() or int(declared) > self._max_bytes):
                    status["too_large"] = True
                else:
                    with contextlib.suppress(_BodyTooLarge):
                        await self._app(scope, receive_wrapper, send_wrapper)
                if status["too_large"] and not status["started"]:
                    status["too_large"] = False
                    response = error_response(
                        request_id, ErrorCode.PAYLOAD_TOO_LARGE, "request body exceeds the configured limit"
                    )
                    await response(scope, receive, send_wrapper)
            finally:
                logger.info(
                    "request",
                    extra={
                        "request_id": request_id,
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status["code"],
                        "duration_ms": round((time.monotonic() - started) * 1000, 1),
                    },
                )
