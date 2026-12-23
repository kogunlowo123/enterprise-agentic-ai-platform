"""Tracing, metrics and structured logging.

Telemetry carries identifiers, counts and digests only. Prompts, tool
arguments, documents and credentials are never set as span attributes, and the
log formatter redacts sensitive keys as a second line of defence.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

INSTRUMENTATION_NAME = "enterprise_ai"
REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"(authorization|password|passwd|secret|token|api[_-]?key|signing[_-]?key|grant|cookie|dsn|database_url)",
    re.IGNORECASE,
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b")
_DSN_PASSWORD = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^:/\s@]+:)[^@\s]+@")

_propagator = TraceContextTextMapPropagator()
_configured = False


def redact(value: Any) -> Any:
    """Return ``value`` with secrets removed, recursing through containers."""
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if _SENSITIVE_KEY.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _BEARER.sub(f"Bearer {REDACTED}", value)
        value = _JWT.sub(REDACTED, value)
        return _DSN_PASSWORD.sub(rf"\1{REDACTED}@", value)
    return value


_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            entry["trace_id"] = format(span_context.trace_id, "032x")
            entry["span_id"] = format(span_context.span_id, "016x")
        extras = {key: value for key, value in record.__dict__.items() if key not in _RESERVED}
        entry.update(redact(extras))
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, default=str, sort_keys=True)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


def configure_tracing(
    service_name: str, *, otlp_endpoint: str | None = None, processor: SpanProcessor | None = None
) -> TracerProvider | None:
    """Install the tracer provider once per process.

    With no endpoint and no processor, spans are still created and propagated
    (so trace ids appear in logs and audit events) but are not exported.
    """
    global _configured
    if _configured:
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if processor is None and otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        processor = BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{otlp_endpoint.rstrip('/')}/v1/traces"))
    if processor is not None:
        provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    _configured = True
    return provider


def tracer() -> trace.Tracer:
    return trace.get_tracer(INSTRUMENTATION_NAME)


@contextmanager
def span(name: str, attributes: Mapping[str, Any] | None = None) -> Iterator[Span]:
    """Start a span, recording an error status (without the message body) on failure."""
    with tracer().start_as_current_span(name, attributes=dict(attributes or {})) as current:
        try:
            yield current
        except Exception as exc:
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


def current_trace_id() -> str | None:
    span_context = trace.get_current_span().get_span_context()
    return format(span_context.trace_id, "032x") if span_context.is_valid else None


def inject_trace_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    carrier = dict(headers or {})
    _propagator.inject(carrier)
    return carrier


def current_traceparent() -> str | None:
    return inject_trace_headers().get("traceparent")


@contextmanager
def remote_parent(traceparent: str | None) -> Iterator[None]:
    """Continue a trace that started in another process."""
    if not traceparent:
        yield
        return
    token = otel_context.attach(_propagator.extract({"traceparent": traceparent}))
    try:
        yield
    finally:
        otel_context.detach(token)


_meter = metrics.get_meter(INSTRUMENTATION_NAME)
workflows_finished = _meter.create_counter(
    "enterprise_ai.workflows.finished", description="Workflows reaching a terminal state"
)
tool_decisions = _meter.create_counter(
    "enterprise_ai.tool.decisions", description="Tool authorization decisions"
)
model_tokens = _meter.create_counter("enterprise_ai.model.tokens", description="Model tokens by direction")
tasks_dead_lettered = _meter.create_counter(
    "enterprise_ai.tasks.dead_lettered", description="Tasks moved to the dead-letter state"
)
