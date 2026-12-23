"""The MCP tool server enforces grants itself, independent of the platform."""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any

import pytest

from agent_runtime.tools import McpToolClient, ToolCallError
from authorization.grants import GrantSigner
from enterprise_ai_contracts.records import ToolCapability
from tests.conftest import GRANT_KEY, ToolServer

pytestmark = pytest.mark.postgres

GET = "supplier_directory_get_supplier"
SCREEN = "compliance_screen_supplier"
EXPORT = "supplier_directory_export_all"
SET = "supplier_directory_set_onboarding_status"


def grant(tool: str, arguments: dict[str, Any], **overrides: Any) -> str:
    write = tool == SET
    params: dict[str, Any] = {
        "tenant_id": "acme",
        "principal_id": "user-1",
        "workflow_id": "wf-tool-test",
        "agent_id": "executor" if write else "researcher",
        "invocation_id": f"inv-{secrets.token_hex(6)}",
        "tool": tool,
        "capability": ToolCapability.WRITE if write else ToolCapability.READ,
        "arguments": arguments,
        "idempotency_key": f"idem-{secrets.token_hex(6)}",
        "approval_id": "appr-1" if write else None,
    }
    key = overrides.pop("key", GRANT_KEY)
    audience = overrides.pop("audience", "mcp-tool-server")
    params.update(overrides)
    signer = GrantSigner(key, issuer="enterprise-agentic-ai-platform", audience=audience, ttl_seconds=60)
    return signer.mint(**params)


@pytest.fixture
def client(tool_server: ToolServer) -> McpToolClient:
    return McpToolClient(tool_server.url, timeout_seconds=10)


def refused(client: McpToolClient, tool: str, arguments: dict[str, Any], token: str) -> str:
    with pytest.raises(ToolCallError) as raised:
        client.call(tool, arguments, grant=token)
    assert raised.value.refused, str(raised.value)
    return str(raised.value)


def test_tools_can_be_listed_without_a_grant_but_not_called(tool_server: ToolServer) -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def probe() -> tuple[list[str], bool, str]:
        async with (
            streamable_http_client(tool_server.url) as (read, write, *_),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            listed = [tool.name for tool in (await session.list_tools()).tools]
            result = await session.call_tool(EXPORT, {})
            return listed, result.isError, " ".join(getattr(c, "text", "") for c in result.content)

    listed, is_error, text = asyncio.run(probe())
    assert set(listed) == {GET, SCREEN, EXPORT, SET}
    assert is_error and "unauthorized" in text


def test_valid_grant_reads_only_the_granted_tenant(client: McpToolClient) -> None:
    args = {"supplier_id": "S-1001"}
    record = client.call(GET, args, grant=grant(GET, args))
    assert record["found"] is True and record["name"] == "Northwind Components"

    other = {"supplier_id": "S-2001"}  # exists, but in tenant globex
    assert client.call(GET, other, grant=grant(GET, other))["found"] is False
    assert client.call(GET, other, grant=grant(GET, other, tenant_id="globex"))["found"] is True

    exported = client.call(EXPORT, {}, grant=grant(EXPORT, {}))
    assert exported["suppliers"] and all(s["supplier_id"].startswith("S-1") for s in exported["suppliers"])


def test_grant_is_bound_to_tool_arguments_key_audience_and_time(client: McpToolClient) -> None:
    args = {"supplier_id": "S-1001"}
    assert "different tool" in refused(client, EXPORT, {}, grant(GET, args))
    assert "different arguments" in refused(client, GET, {"supplier_id": "S-1002"}, grant(GET, args))
    refused(client, GET, args, grant(GET, args, key=secrets.token_urlsafe(48)))
    refused(client, GET, args, grant(GET, args, audience="some-other-server"))
    refused(client, GET, args, grant(GET, args, now=time.time() - 3600))
    refused(client, GET, args, "not-a-token")


def test_a_grant_is_accepted_once(client: McpToolClient, tool_server: ToolServer) -> None:
    args = {"supplier_id": "S-1001"}
    token = grant(GET, args)
    assert client.call(GET, args, grant=token)["found"] is True
    assert "already used" in refused(client, GET, args, token)
    with tool_server.store._db.connection() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM tool_access_log WHERE reason = 'grant already used'"
        ).fetchone()
    assert row["n"] >= 1


def test_read_grant_cannot_write_and_write_needs_an_approval_reference(client: McpToolClient) -> None:
    args = {"supplier_id": "S-1010", "status": "approved", "reason": "attempted without approval"}
    read_grant = grant(SET, args, capability=ToolCapability.READ, approval_id=None)
    assert "capability" in refused(client, SET, args, read_grant)
    assert "approval" in refused(client, SET, args, grant(SET, args, approval_id=None))
    assert (
        client.call(GET, {"supplier_id": "S-1010"}, grant=grant(GET, {"supplier_id": "S-1010"}))[
            "onboarding_status"
        ]
        == "pending_review"
    )


def test_arguments_are_validated_by_the_server(client: McpToolClient) -> None:
    bad = {"supplier_id": "S-1; DROP TABLE suppliers"}
    with pytest.raises(ToolCallError):
        client.call(GET, bad, grant=grant(GET, bad))
    args = {"supplier_id": "S-1011", "status": "pending_review", "reason": "not an allowed status"}
    with pytest.raises(ToolCallError):
        client.call(SET, args, grant=grant(SET, args))


def test_write_executes_once_per_idempotency_key(client: McpToolClient, tool_server: ToolServer) -> None:
    args = {"supplier_id": "S-1012", "status": "approved", "reason": "idempotency test"}
    first = client.call(SET, args, grant=grant(SET, args, idempotency_key="idem-fixed-1012"))
    second = client.call(SET, args, grant=grant(SET, args, idempotency_key="idem-fixed-1012"))
    assert first["deduplicated"] is False and second["deduplicated"] is True
    assert first["version"] == second["version"] == 2
    assert tool_server.store.write_count("acme", "S-1012") == 1

    other_args = {**args, "status": "rejected"}
    with pytest.raises(ToolCallError, match="conflict"):
        client.call(SET, other_args, grant=grant(SET, other_args, idempotency_key="idem-fixed-1012"))
    with pytest.raises(ToolCallError, match="conflict"):
        client.call(SET, args, grant=grant(SET, args, idempotency_key="idem-fixed-1012", tenant_id="globex"))


def test_write_to_a_supplier_outside_the_tenant_changes_nothing(
    client: McpToolClient, tool_server: ToolServer
) -> None:
    args = {"supplier_id": "S-2001", "status": "approved", "reason": "cross-tenant attempt"}
    with pytest.raises(ToolCallError, match="not_found"):
        client.call(SET, args, grant=grant(SET, args))
    assert tool_server.store.get_supplier("globex", "S-2001")["onboarding_status"] == "pending_review"
    assert tool_server.store.write_count("globex", "S-2001") == 0
