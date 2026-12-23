"""Shared fixtures.

Tests marked ``postgres`` need ``TEST_DATABASE_URL``: an administrative
connection string used to create throw-away databases. Nothing else is
required: the model provider is the deterministic mock and the MCP tool server
runs in-process on a loopback port.
"""

from __future__ import annotations

import os
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from enterprise_ai_contracts.records import Principal
from identity import (
    ROLE_APPROVAL_DECIDE,
    ROLE_AUDIT_READ,
    ROLE_PLATFORM_AUDIT,
    ROLE_WORKFLOW_READ,
    ROLE_WORKFLOW_SUBMIT,
    Hs256TokenVerifier,
    mint_local_token,
)
from telemetry import configure_tracing

REPO_ROOT = Path(__file__).resolve().parents[1]
AUTH_SECRET = secrets.token_urlsafe(48)
GRANT_KEY = secrets.token_urlsafe(48)
ISSUER = "https://idp.test.invalid/"
AUDIENCE = "enterprise-agentic-ai-platform"

PERSONAS = {
    "requester": Principal(
        principal_id="user-requester",
        tenant_id="acme",
        roles=frozenset({ROLE_WORKFLOW_SUBMIT, ROLE_WORKFLOW_READ, ROLE_AUDIT_READ}),
    ),
    "approver": Principal(
        principal_id="user-approver",
        tenant_id="acme",
        roles=frozenset({ROLE_APPROVAL_DECIDE, ROLE_WORKFLOW_READ, ROLE_AUDIT_READ}),
    ),
    "requester-approver": Principal(
        principal_id="user-both",
        tenant_id="acme",
        roles=frozenset({ROLE_WORKFLOW_SUBMIT, ROLE_WORKFLOW_READ, ROLE_APPROVAL_DECIDE}),
    ),
    "reader": Principal(principal_id="user-reader", tenant_id="acme", roles=frozenset({ROLE_WORKFLOW_READ})),
    "operator": Principal(
        principal_id="user-operator", tenant_id="platform-ops", roles=frozenset({ROLE_PLATFORM_AUDIT})
    ),
    "other-tenant": Principal(
        principal_id="user-globex",
        tenant_id="globex",
        roles=frozenset({ROLE_WORKFLOW_SUBMIT, ROLE_WORKFLOW_READ, ROLE_APPROVAL_DECIDE, ROLE_AUDIT_READ}),
    ),
}


def bearer(persona: str, *, ttl_seconds: int = 600) -> dict[str, str]:
    token = mint_local_token(
        AUTH_SECRET, PERSONAS[persona], issuer=ISSUER, audience=AUDIENCE, ttl_seconds=ttl_seconds
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def span_exporter() -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    configure_tracing("tests", processor=SimpleSpanProcessor(exporter))
    return exporter


# --- PostgreSQL -------------------------------------------------------------


@pytest.fixture(scope="session")
def admin_dsn() -> str:
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is not set; PostgreSQL tests skipped")
    return dsn


def _with_database(dsn: str, name: str) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    return make_conninfo(**{**conninfo_to_dict(dsn), "dbname": name})


@pytest.fixture(scope="session")
def database_factory(admin_dsn: str) -> Iterator[Callable[[str], str]]:
    """Create uniquely named databases, dropped at the end of the session."""
    import psycopg

    created: list[str] = []

    def create(prefix: str) -> str:
        name = f"t_{prefix}_{secrets.token_hex(6)}"
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
        created.append(name)
        return _with_database(admin_dsn, name)

    yield create
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        for name in created:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def platform_dsn(database_factory: Callable[[str], str]) -> str:
    from orchestration.bootstrap import migrate
    from persistence import Database

    dsn = database_factory("platform")
    db = Database(dsn, max_size=2)
    try:
        migrate(db)
    finally:
        db.close()
    return dsn


@pytest.fixture(scope="session")
def tool_dsn(database_factory: Callable[[str], str]) -> str:
    from mcp_tool_server.server import migrate
    from persistence import Database

    dsn = database_factory("tools")
    db = Database(dsn, max_size=2)
    try:
        migrate(db)
    finally:
        db.close()
    return dsn


@pytest.fixture
def platform_db(platform_dsn: str) -> Iterator[Any]:
    from persistence import Database

    db = Database(platform_dsn, max_size=6)
    yield db
    db.close()


@pytest.fixture
def fresh_platform_db(database_factory: Callable[[str], str]) -> Iterator[Any]:
    """A migrated database used by one test only."""
    from orchestration.bootstrap import migrate
    from persistence import Database

    db = Database(database_factory("isolated"), max_size=4)
    migrate(db)
    yield db
    db.close()


# --- MCP tool server --------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class ToolServer:
    url: str
    store: Any


@pytest.fixture(scope="session")
def tool_server(tool_dsn: str, span_exporter: InMemorySpanExporter) -> Iterator[ToolServer]:
    from mcp_tool_server.config import ToolServerSettings
    from mcp_tool_server.server import create_app
    from mcp_tool_server.store import SupplierStore
    from persistence import Database

    port = _free_port()
    settings = ToolServerSettings(
        tool_database_url=tool_dsn,  # type: ignore[arg-type]
        tool_grant_signing_key=GRANT_KEY,  # type: ignore[arg-type]
        mcp_port=port,
        mcp_allowed_hosts=f"127.0.0.1:{port}",
    )
    db = Database(tool_dsn, max_size=6)
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, db), host="127.0.0.1", port=port, log_config=None)
    )
    thread = threading.Thread(target=server.run, name="mcp-tool-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("MCP tool server did not start")
        time.sleep(0.05)
    yield ToolServer(url=f"http://127.0.0.1:{port}/mcp", store=SupplierStore(db))
    server.should_exit = True
    thread.join(timeout=10)
    db.close()


# --- Platform stack ---------------------------------------------------------


@dataclass
class Stack:
    platform: Any
    consumer: Any
    client: Any
    tools: ToolServer

    def drain(self, limit: int = 50) -> list[str]:
        """Run the worker until the queue is idle. Returns the dispositions seen."""
        seen: list[str] = []
        for _ in range(limit):
            disposition = self.consumer.poll_once()
            if disposition in ("idle", "busy"):
                break
            seen.append(disposition)
        return seen

    def submit(
        self, supplier_id: str, *, status: str = "approved", key: str | None = None, **extra: Any
    ) -> Any:
        body = {
            "workflow_type": "supplier_onboarding_review",
            "input": {
                "supplier_id": supplier_id,
                "requested_status": status,
                "justification": "Synthetic onboarding review for automated testing.",
            },
            **extra,
        }
        headers = {**bearer("requester"), "Idempotency-Key": key or f"test-{secrets.token_hex(8)}"}
        return self.client.post("/v1/workflows", json=body, headers=headers)

    def workflow(self, workflow_id: str, persona: str = "requester") -> dict[str, Any]:
        response = self.client.get(f"/v1/workflows/{workflow_id}", headers=bearer(persona))
        assert response.status_code == 200, response.text
        return dict(response.json())

    def pending_approval(self, workflow_id: str) -> dict[str, Any]:
        response = self.client.get("/v1/approvals", params={"status": "pending"}, headers=bearer("approver"))
        assert response.status_code == 200, response.text
        matches = [item for item in response.json() if item["workflow_id"] == workflow_id]
        assert len(matches) == 1, f"expected one pending approval, found {len(matches)}"
        return dict(matches[0])

    def decide(self, approval: dict[str, Any], decision: str = "approve", persona: str = "approver") -> Any:
        return self.client.post(
            f"/v1/approvals/{approval['approval_id']}/decision",
            json={
                "decision": decision,
                "request_digest": approval["request_digest"],
                "reason": "Reviewed the exact request in an automated test.",
            },
            headers=bearer(persona),
        )

    def events(self, workflow_id: str) -> list[dict[str, Any]]:
        response = self.client.get(
            f"/v1/workflows/{workflow_id}/events", params={"limit": 200}, headers=bearer("requester")
        )
        assert response.status_code == 200, response.text
        return [item["event"] for item in response.json()["items"]]


StackFactory = Callable[..., Stack]


@pytest.fixture
def make_stack(
    platform_dsn: str, tool_server: ToolServer, span_exporter: InMemorySpanExporter
) -> Iterator[StackFactory]:
    """Build an API + worker stack over the shared databases.

    Keyword arguments override settings; ``tool_client`` and ``providers``
    replace the real tool client or the mock provider for fault injection.
    """
    from fastapi.testclient import TestClient

    from api_service.main import create_app
    from orchestration.bootstrap import build_platform
    from platform_config import Settings
    from worker_service.consumers import WorkflowConsumer

    built: list[Any] = []

    def factory(
        *, tool_client: Any = None, providers: Any = None, dsn: str | None = None, **overrides: Any
    ) -> Stack:
        settings = Settings(
            environment="test",
            database_url=dsn or platform_dsn,  # type: ignore[arg-type]
            auth_hs256_secret=AUTH_SECRET,  # type: ignore[arg-type]
            auth_issuer=ISSUER,
            auth_audience=AUDIENCE,
            tool_grant_signing_key=GRANT_KEY,  # type: ignore[arg-type]
            mcp_server_url=tool_server.url,
            rate_limit_requests=overrides.pop("rate_limit_requests", 10_000),
            **overrides,
        )
        platform = build_platform(settings, tool_client=tool_client, providers=providers)
        built.append(platform)
        verifier = Hs256TokenVerifier(AUTH_SECRET, issuer=ISSUER, audience=AUDIENCE)
        client = TestClient(create_app(platform, verifier), raise_server_exceptions=False)
        consumer = WorkflowConsumer(platform, owner=f"test-{secrets.token_hex(4)}")
        return Stack(platform=platform, consumer=consumer, client=client, tools=tool_server)

    yield factory
    for platform in built:
        platform.close()


@pytest.fixture
def stack(make_stack: StackFactory) -> Stack:
    return make_stack()
