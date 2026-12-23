"""Composition root shared by the API and the worker."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from langgraph.checkpoint.postgres import PostgresSaver

from agent_runtime import AgentRunner
from agent_runtime.prompts import PromptRegistry
from agent_runtime.tools import McpToolClient, ToolClient, ToolGateway
from agents import mock_responders
from agents.toolkit import RESULT_MODELS
from approvals import ApprovalService
from authorization import ToolPolicy
from authorization.grants import GrantSigner
from model_gateway.providers import ModelProvider
from model_gateway.providers.mock import MockProvider
from model_gateway.routing import AliasTable, ModelGateway
from orchestration import WorkflowEngine
from orchestration.supplier_onboarding import WorkflowDeps
from persistence import Database, apply_migrations
from persistence.audit import AuditLog
from persistence.queue import TaskQueue
from persistence.stores import ApprovalStore, ToolLedger, WorkflowStore
from platform_config import REPO_ROOT, Settings

MIGRATIONS_DIR = REPO_ROOT / "migrations"


@dataclass(frozen=True)
class Platform:
    settings: Settings
    db: Database
    workflows: WorkflowStore
    ledger: ToolLedger
    approvals: ApprovalService
    approval_store: ApprovalStore
    audit: AuditLog
    queue: TaskQueue
    policy: ToolPolicy
    engine: WorkflowEngine

    def close(self) -> None:
        self.db.close()


def migrate(db: Database, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply platform migrations and create the checkpoint tables."""
    applied = apply_migrations(db, directory)
    PostgresSaver(db.pool).setup()
    return applied


def build_platform(
    settings: Settings,
    *,
    tool_client: ToolClient | None = None,
    providers: dict[str, ModelProvider] | None = None,
) -> Platform:
    db = Database(settings.database_url.get_secret_value())
    workflows = WorkflowStore(db)
    ledger = ToolLedger(db)
    approval_store = ApprovalStore(db)
    approvals = ApprovalService(approval_store, ttl_seconds=settings.approval_ttl_seconds)
    audit = AuditLog(db)
    queue = TaskQueue(db, max_attempts=settings.worker_max_attempts)
    policy = ToolPolicy.from_file(settings.tool_policy_path)
    gateway = ModelGateway(
        AliasTable.from_file(settings.model_aliases_path),
        providers or {"mock": MockProvider(mock_responders())},
        timeout_seconds=settings.model_timeout_seconds,
        max_retries=settings.model_max_retries,
    )
    tools = ToolGateway(
        policy=policy,
        signer=GrantSigner(
            settings.tool_grant_signing_key.get_secret_value(),
            issuer=settings.tool_grant_issuer,
            audience=settings.tool_grant_audience,
            ttl_seconds=settings.tool_grant_ttl_seconds,
        ),
        client=tool_client
        or McpToolClient(settings.mcp_server_url, timeout_seconds=settings.mcp_timeout_seconds),
        ledger=ledger,
        result_models=RESULT_MODELS,
    )
    deps = WorkflowDeps(
        runner=AgentRunner(gateway, PromptRegistry(settings.prompts_root)),
        tools=tools,
        approvals=approvals,
        policy=policy,
        sink=audit,
    )
    engine = WorkflowEngine(deps, PostgresSaver(db.pool))
    return Platform(
        settings=settings,
        db=db,
        workflows=workflows,
        ledger=ledger,
        approvals=approvals,
        approval_store=approval_store,
        audit=audit,
        queue=queue,
        policy=policy,
        engine=engine,
    )
