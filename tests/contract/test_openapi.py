from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from api_service.main import build_app
from platform_config import Settings

DOCUMENT = (
    Path(__file__).resolve().parents[2]
    / "packages/enterprise_ai_contracts/schemas/openapi/agentic-platform-api.v1.json"
)


@pytest.fixture(scope="module")
def generated() -> dict[str, Any]:
    settings = Settings(database_url="postgresql://unused", tool_grant_signing_key="unused")  # type: ignore[arg-type]
    return dict(build_app(settings).openapi())


def test_committed_openapi_document_matches_the_application(generated: dict[str, Any]) -> None:
    committed = json.loads(DOCUMENT.read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(generated)), "run: python scripts/export_openapi.py"


def test_expected_operations_are_published(generated: dict[str, Any]) -> None:
    operations = {(method.upper(), path) for path, item in generated["paths"].items() for method in item}
    assert operations == {
        ("GET", "/healthz"),
        ("GET", "/readyz"),
        ("POST", "/v1/workflows"),
        ("GET", "/v1/workflows/{workflow_id}"),
        ("GET", "/v1/workflows/{workflow_id}/events"),
        ("GET", "/v1/workflows/{workflow_id}/history"),
        ("GET", "/v1/approvals"),
        ("GET", "/v1/approvals/{approval_id}"),
        ("POST", "/v1/approvals/{approval_id}/decision"),
        ("GET", "/v1/audit/verify"),
    }


def test_versioned_operations_document_the_error_envelope(generated: dict[str, Any]) -> None:
    for path, item in generated["paths"].items():
        if not path.startswith("/v1/"):
            continue
        for operation in item.values():
            for status in ("401", "403", "404", "409", "422", "429"):
                schema = operation["responses"][status]["content"]["application/json"]["schema"]
                assert schema == {"$ref": "#/components/schemas/ErrorEnvelope"}, (path, status)
