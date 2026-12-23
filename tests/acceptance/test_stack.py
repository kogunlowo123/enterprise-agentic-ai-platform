"""Acceptance gate for the running Compose stack.

    PLATFORM_BASE_URL=http://127.0.0.1:8080 pytest tests/acceptance

``EAIP_AUTH_HS256_SECRET`` must match the stack (it is read from ``.env`` when
not exported). Set ``EAIP_ACCEPTANCE_RESTART_CMD`` to the command (or commands
joined by ``&&``) that restarts the API and worker containers to include the
restart-survival check.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance import scenarios

pytestmark = pytest.mark.stack


def _env(name: str, default: str | None = None) -> str | None:
    if name in os.environ:
        return os.environ[name]
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key == name and value:
                return value
    return default


@pytest.fixture(scope="module")
def api() -> Iterator[scenarios.Api]:
    base_url = os.environ.get("PLATFORM_BASE_URL")
    if not base_url:
        pytest.skip("PLATFORM_BASE_URL is not set; stack acceptance tests skipped")
    secret = _env("EAIP_AUTH_HS256_SECRET")
    assert secret, "EAIP_AUTH_HS256_SECRET is required to mint local tokens"
    client = scenarios.Api(
        base_url,
        secret,
        issuer=_env("EAIP_AUTH_ISSUER", "https://idp.local.invalid/") or "",
        audience=_env("EAIP_AUTH_AUDIENCE", "enterprise-agentic-ai-platform") or "",
    )
    client.wait_ready()
    yield client
    client.close()


def test_six_agent_workflow_with_approval_write_and_verification(api: scenarios.Api) -> None:
    evidence = scenarios.approved_write(api)
    assert evidence["usage"]["steps"] == 7 and evidence["approval_replay_status"] == 409


def test_state_survives_service_restart_while_awaiting_approval(api: scenarios.Api) -> None:
    command = os.environ.get("EAIP_ACCEPTANCE_RESTART_CMD")
    if not command:
        pytest.skip("EAIP_ACCEPTANCE_RESTART_CMD is not set; restart check skipped")
    evidence = scenarios.approved_write(api, restart_command=command)
    assert evidence["restarted_while_awaiting_approval"] is True
    assert evidence["agent_steps"].count("supervisor") == 1


def test_ungranted_tool_request_is_denied_and_audited(api: scenarios.Api) -> None:
    assert scenarios.denied_tool(api)["denied_by"] == "policy"


def test_policy_rejects_before_approval(api: scenarios.Api) -> None:
    assert scenarios.policy_rejection(api)["outcome"]["code"] == "screening_hit"


def test_budget_stops_a_runaway_workflow(api: scenarios.Api) -> None:
    assert scenarios.budget_stop(api)["outcome"]["code"] == "budget_exceeded"


def test_unauthenticated_and_cross_tenant_access_is_refused(api: scenarios.Api) -> None:
    assert scenarios.access_controls(api)["other_tenant_read"] == 404


def test_audit_chain_is_intact(api: scenarios.Api) -> None:
    assert scenarios.audit_integrity(api)["valid"] is True
