from __future__ import annotations

import base64
import json
import logging

from enterprise_ai_contracts import telemetry as attrs
from telemetry import REDACTED, JsonLogFormatter, redact


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


# A token-shaped value built at import time, so no token literal sits in the source.
JWT = ".".join(_encode(part) for part in (b'{"alg":"HS256"}', b'{"sub":"synthetic"}', b"signature-value"))


def test_sensitive_keys_are_redacted_recursively() -> None:
    value = {
        "Authorization": "Bearer abc",
        "nested": {"tool_grant_signing_key": "k", "api_key": "k", "password": "p", "safe": "visible"},
        "items": [{"token": "t"}, "plain"],
    }
    cleaned = redact(value)
    assert cleaned["Authorization"] == REDACTED
    assert cleaned["nested"] == {
        "tool_grant_signing_key": REDACTED,
        "api_key": REDACTED,
        "password": REDACTED,
        "safe": "visible",
    }
    assert cleaned["items"] == [{"token": REDACTED}, "plain"]


def test_secrets_embedded_in_strings_are_redacted() -> None:
    assert JWT not in redact(f"calling tool with {JWT}")
    assert "s3cr3t-value" not in redact("Authorization: Bearer s3cr3t-value-123")
    cleaned = redact("connect postgresql://platform_app:hunter2pass@postgres:5432/platform failed")
    assert "hunter2pass" not in cleaned and "platform_app" in cleaned and "postgres:5432" in cleaned


def test_log_formatter_emits_json_and_redacts_message_and_extras() -> None:
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "grant %s issued", (JWT,), None)
    record.workflow_id = "wf-1"
    record.authorization = f"Bearer {JWT}"
    entry = json.loads(JsonLogFormatter().format(record))
    assert entry["workflow_id"] == "wf-1"
    assert entry["authorization"] == REDACTED
    assert JWT not in json.dumps(entry)
    assert entry["level"] == "INFO" and entry["timestamp"].endswith("+00:00")


def test_attribute_names_are_namespaced() -> None:
    assert attrs.ALL_ATTRIBUTES
    assert all(name.startswith(("enterprise_ai.", "gen_ai.")) for name in attrs.ALL_ATTRIBUTES)
