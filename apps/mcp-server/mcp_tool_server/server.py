"""MCP tool server entry point: ``python -m mcp_tool_server.server``."""

from __future__ import annotations

from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from authorization.grants import GrantVerifier
from mcp_tool_server.authorization import ToolAuthorizer
from mcp_tool_server.config import ToolServerSettings, get_settings
from mcp_tool_server.store import SupplierStore
from mcp_tool_server.tools import register_tools
from persistence import Database, apply_migrations
from telemetry import configure_logging, configure_tracing

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def migrate(db: Database) -> list[str]:
    return apply_migrations(db, MIGRATIONS_DIR, table="tool_schema_migrations")


def create_server(settings: ToolServerSettings, db: Database) -> FastMCP:
    mcp = FastMCP(
        "supplier-tools",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=[],
        ),
    )
    store = SupplierStore(db)
    verifier = GrantVerifier(
        settings.tool_grant_signing_key.get_secret_value(),
        issuer=settings.tool_grant_issuer,
        audience=settings.tool_grant_audience,
    )
    register_tools(mcp, store, ToolAuthorizer(verifier, store))

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/readyz", methods=["GET"])
    async def readyz(_request: Request) -> JSONResponse:
        try:
            ready = db.ping()
        except Exception:
            ready = False
        return JSONResponse(
            {"status": "ready" if ready else "unavailable"}, status_code=200 if ready else 503
        )

    return mcp


def create_app(settings: ToolServerSettings, db: Database) -> Starlette:
    return create_server(settings, db).streamable_http_app()


def main() -> None:
    configure_logging()
    settings = get_settings()
    configure_tracing("mcp-tool-server", otlp_endpoint=settings.otel_exporter_otlp_endpoint)
    db = Database(settings.tool_database_url.get_secret_value(), max_size=5)
    try:
        uvicorn.run(
            create_app(settings, db),
            host=settings.mcp_host,
            port=settings.mcp_port,
            log_config=None,
            access_log=False,
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
