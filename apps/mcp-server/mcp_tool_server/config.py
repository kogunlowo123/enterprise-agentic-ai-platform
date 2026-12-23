from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ToolServerSettings(BaseSettings):
    """The tool server receives only what it needs: its own database and the
    key to verify grants. It has no access to the platform database."""

    model_config = SettingsConfigDict(env_prefix="EAIP_", extra="ignore")

    tool_database_url: SecretStr
    tool_grant_signing_key: SecretStr
    tool_grant_issuer: str = "enterprise-agentic-ai-platform"
    tool_grant_audience: str = "mcp-tool-server"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8081, ge=1, le=65535)
    # Host header values accepted by the server (DNS-rebinding protection).
    mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*"
    otel_exporter_otlp_endpoint: str | None = None

    @property
    def allowed_hosts(self) -> list[str]:
        return [host.strip() for host in self.mcp_allowed_hosts.split(",") if host.strip()]


@lru_cache(maxsize=1)
def get_settings() -> ToolServerSettings:
    return ToolServerSettings()
