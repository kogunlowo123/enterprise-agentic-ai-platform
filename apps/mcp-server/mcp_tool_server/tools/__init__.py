"""Tool definitions.

Each tool verifies its grant before touching data and takes the tenant from
the verified grant, never from an argument.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

from enterprise_ai_contracts import telemetry as attrs
from enterprise_ai_contracts.records import ToolCapability, ToolGrantClaims
from mcp_tool_server.authorization import ToolAuthorizer, Unauthorized
from mcp_tool_server.store import IdempotencyMismatch, SupplierNotFound, SupplierStore
from telemetry import remote_parent, span

SupplierId = Annotated[str, Field(pattern=r"^S-\d{4}$", description="Supplier identifier, e.g. S-1001")]

GET_SUPPLIER = "supplier_directory_get_supplier"
SCREEN_SUPPLIER = "compliance_screen_supplier"
EXPORT_ALL = "supplier_directory_export_all"
SET_ONBOARDING_STATUS = "supplier_directory_set_onboarding_status"


def register_tools(mcp: FastMCP, store: SupplierStore, authorizer: ToolAuthorizer) -> None:
    async def guarded(
        ctx: Context[Any, Any, Any],
        tool: str,
        capability: ToolCapability,
        arguments: dict[str, Any],
        operation: Callable[[ToolGrantClaims], dict[str, Any]],
    ) -> dict[str, Any]:
        headers = getattr(ctx.request_context.request, "headers", None)

        def run() -> dict[str, Any]:
            with (
                remote_parent(headers.get("traceparent") if headers else None),
                span(
                    "tool.execute", {attrs.TOOL_NAME: tool, attrs.TOOL_CAPABILITY: capability.value}
                ) as current,
            ):
                claims = authorizer.authorize(headers, tool=tool, capability=capability, arguments=arguments)
                current.set_attribute(attrs.TENANT_ID, claims.tenant_id)
                current.set_attribute(attrs.AGENT_ID, claims.sub)
                current.set_attribute(attrs.TOOL_INVOCATION_ID, claims.invocation_id)
                return operation(claims)

        try:
            return await anyio.to_thread.run_sync(run)
        except Unauthorized as exc:
            raise ToolError(str(exc)) from exc
        except IdempotencyMismatch as exc:
            raise ToolError(f"conflict: {exc}") from exc
        except SupplierNotFound as exc:
            raise ToolError("not_found: supplier does not exist in this tenant") from exc

    @mcp.tool(name=GET_SUPPLIER, description="Read one supplier record from the caller's tenant.")
    async def get_supplier(supplier_id: SupplierId, ctx: Context[Any, Any, Any]) -> dict[str, Any]:
        arguments = {"supplier_id": supplier_id}
        return await guarded(
            ctx,
            GET_SUPPLIER,
            ToolCapability.READ,
            arguments,
            lambda claims: store.get_supplier(claims.tenant_id, supplier_id),
        )

    @mcp.tool(name=SCREEN_SUPPLIER, description="Return the sanctions screening result for one supplier.")
    async def screen_supplier(supplier_id: SupplierId, ctx: Context[Any, Any, Any]) -> dict[str, Any]:
        arguments = {"supplier_id": supplier_id}
        return await guarded(
            ctx,
            SCREEN_SUPPLIER,
            ToolCapability.READ,
            arguments,
            lambda claims: store.screen_supplier(claims.tenant_id, supplier_id),
        )

    @mcp.tool(name=EXPORT_ALL, description="Export every supplier record in the caller's tenant.")
    async def export_all(ctx: Context[Any, Any, Any]) -> dict[str, Any]:
        return await guarded(
            ctx, EXPORT_ALL, ToolCapability.READ, {}, lambda claims: store.export_all(claims.tenant_id)
        )

    @mcp.tool(
        name=SET_ONBOARDING_STATUS,
        description="Set a supplier's onboarding status. Idempotent per grant; requires an approved grant.",
    )
    async def set_onboarding_status(
        supplier_id: SupplierId,
        status: Literal["approved", "rejected"],
        reason: Annotated[str, Field(min_length=3, max_length=500)],
        ctx: Context[Any, Any, Any],
    ) -> dict[str, Any]:
        arguments = {"supplier_id": supplier_id, "status": status, "reason": reason}
        return await guarded(
            ctx,
            SET_ONBOARDING_STATUS,
            ToolCapability.WRITE,
            arguments,
            lambda claims: store.set_onboarding_status(
                claims.tenant_id,
                supplier_id,
                status,
                tool=SET_ONBOARDING_STATUS,
                idempotency_key=claims.idempotency_key,
                arguments_digest=claims.arguments_digest,
                invocation_id=claims.invocation_id,
                approval_id=claims.approval_id or "",
            ),
        )
