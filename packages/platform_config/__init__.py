"""Runtime configuration, read once from the environment.

Secrets have no defaults. A process that needs one and does not receive it
fails at start-up rather than running with a guessable value.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EAIP_", extra="ignore")

    environment: Literal["local", "test", "production"] = "local"
    service_name: str = "enterprise-agentic-ai-platform"

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8080, ge=1, le=65535)

    database_url: SecretStr
    tool_database_url: SecretStr | None = None

    # Identity. ``hs256`` is for the local profile only; production uses ``jwks``.
    auth_mode: Literal["hs256", "jwks"] = "hs256"
    auth_hs256_secret: SecretStr | None = None
    auth_jwks_url: str | None = None
    auth_issuer: str = "https://idp.local.invalid/"
    auth_audience: str = "enterprise-agentic-ai-platform"

    # Tool grants: signed by the platform, verified by the MCP tool server.
    tool_grant_signing_key: SecretStr
    tool_grant_issuer: str = "enterprise-agentic-ai-platform"
    tool_grant_audience: str = "mcp-tool-server"
    tool_grant_ttl_seconds: int = Field(default=60, ge=5, le=300)

    mcp_server_url: str = "http://127.0.0.1:8081/mcp"
    mcp_timeout_seconds: float = Field(default=10.0, gt=0, le=120)

    model_provider: Literal["mock"] = "mock"
    model_timeout_seconds: float = Field(default=15.0, gt=0, le=600)
    model_max_retries: int = Field(default=2, ge=0, le=5)

    approval_ttl_seconds: int = Field(default=900, ge=30, le=86_400)

    rate_limit_requests: int = Field(default=60, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    max_request_bytes: int = Field(default=65_536, ge=1_024)

    worker_concurrency: int = Field(default=2, ge=1, le=32)
    worker_lease_seconds: int = Field(default=60, ge=5, le=3_600)
    worker_poll_seconds: float = Field(default=0.5, gt=0, le=30)
    worker_max_attempts: int = Field(default=3, ge=1, le=20)

    tool_policy_path: Path = REPO_ROOT / "config" / "tool_policy.yaml"
    model_aliases_path: Path = REPO_ROOT / "packages" / "model_gateway" / "aliases" / "aliases.yaml"
    prompts_root: Path = REPO_ROOT / "prompts"

    otel_exporter_otlp_endpoint: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
