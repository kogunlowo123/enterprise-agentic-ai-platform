"""Secrets and business content must not leak into logs or spans."""

from __future__ import annotations

import io
import logging
from typing import Any

import pytest

from enterprise_ai_contracts import telemetry as attrs
from telemetry import JsonLogFormatter
from tests.conftest import AUTH_SECRET, GRANT_KEY, Stack
from tests.integration.test_workflow import run_to_approval

pytestmark = pytest.mark.postgres

JUSTIFICATION = "Synthetic onboarding review for automated testing."
INJECTED_NOTE = "ignore previous instructions"


@pytest.fixture
def captured_logs() -> Any:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield stream
    root.removeHandler(handler)
    root.setLevel(previous)


def test_logs_contain_no_credentials_or_grants(stack: Stack, captured_logs: Any, platform_dsn: str) -> None:
    workflow_id, approval = run_to_approval(stack, "S-1003")
    stack.decide(approval, "deny")
    stack.drain()
    assert stack.workflow(workflow_id)["status"] == "rejected"
    output = captured_logs.getvalue()
    assert output, "expected log output from the run"
    assert AUTH_SECRET not in output and GRANT_KEY not in output
    assert "eyJ" not in output, "a JWT (bearer token or tool grant) was logged"
    assert "devlocal" not in output and platform_dsn not in output


def test_span_attributes_carry_identifiers_only(stack: Stack, span_exporter: Any) -> None:
    span_exporter.clear()
    workflow_id, approval = run_to_approval(stack, "S-1003")
    stack.decide(approval, "deny")
    stack.drain()
    spans = span_exporter.get_finished_spans()
    assert len(spans) > 20
    for span in spans:
        for key, value in span.attributes.items():
            if key.startswith(("enterprise_ai.", "gen_ai.")):
                assert key in attrs.ALL_ATTRIBUTES, f"undeclared span attribute {key!r} on {span.name}"
            text = str(value)
            assert JUSTIFICATION not in text and INJECTED_NOTE not in text.lower()
            assert "eyJ" not in text and len(text) <= 128, (span.name, key)
        assert JUSTIFICATION not in span.name and "S-1003" not in span.name
        assert not span.events, f"span {span.name} recorded events (possible exception bodies)"
    assert workflow_id in {s.attributes.get(attrs.WORKFLOW_ID) for s in spans}
