"""Per-agent, per-tool authorization with default deny.

A tool call is allowed only when the policy file names the tool, grants it to
the calling agent, and every argument satisfies the grant's constraints.
Nothing a model produces can widen a grant: the decision is a pure function of
the policy file, the agent identity fixed in code, and the proposed call.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from enterprise_ai_contracts.records import ToolCapability


class PolicyError(Exception):
    """The policy file is invalid. Raised at load time, never at decision time."""


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capability: ToolCapability
    classification: str = "internal"


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str
    requires_approval: bool = False
    # Argument name -> allowed values. ``None`` accepts any value of the right
    # type; names not listed here are rejected.
    arguments: dict[str, list[Any] | None] = Field(default_factory=dict)


class AgentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    allow: list[Grant] = Field(default_factory=list)


class PolicyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    tools: dict[str, ToolDefinition]
    agents: dict[str, AgentPolicy]

    @model_validator(mode="after")
    def _check(self) -> PolicyDocument:
        for agent_id, agent in self.agents.items():
            seen: set[str] = set()
            for grant in agent.allow:
                if grant.tool not in self.tools:
                    raise ValueError(f"agent {agent_id!r} is granted undefined tool {grant.tool!r}")
                if grant.tool in seen:
                    raise ValueError(f"agent {agent_id!r} has duplicate grants for {grant.tool!r}")
                seen.add(grant.tool)
                is_write = self.tools[grant.tool].capability is ToolCapability.WRITE
                if is_write and not grant.requires_approval:
                    raise ValueError(
                        f"agent {agent_id!r}: write tool {grant.tool!r} must set requires_approval"
                    )
        return self


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    policy_version: str
    capability: ToolCapability | None = None
    requires_approval: bool = False


class ToolPolicy:
    def __init__(self, document: PolicyDocument, policy_version: str) -> None:
        self._document = document
        self.policy_version = policy_version

    @classmethod
    def from_file(cls, path: Path) -> ToolPolicy:
        raw = path.read_bytes()
        return cls.from_text(raw.decode("utf-8"))

    @classmethod
    def from_text(cls, text: str) -> ToolPolicy:
        try:
            document = PolicyDocument.model_validate(yaml.safe_load(text))
        except (yaml.YAMLError, ValueError) as exc:
            raise PolicyError(str(exc)) from exc
        version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        return cls(document, f"{document.version}-{version}")

    def tools_for(self, agent_id: str) -> list[str]:
        agent = self._document.agents.get(agent_id)
        return [grant.tool for grant in agent.allow] if agent else []

    def decide(self, agent_id: str, tool: str, arguments: dict[str, Any]) -> Decision:
        def deny(reason: str) -> Decision:
            return Decision(False, reason, self.policy_version)

        definition = self._document.tools.get(tool)
        if definition is None:
            return deny("tool is not defined in policy")
        agent = self._document.agents.get(agent_id)
        if agent is None:
            return deny("agent has no policy entry")
        grant = next((g for g in agent.allow if g.tool == tool), None)
        if grant is None:
            return deny("agent is not granted this tool")
        unexpected = sorted(set(arguments) - set(grant.arguments))
        if unexpected:
            return deny(f"arguments not permitted by grant: {', '.join(unexpected)}")
        for name, allowed in grant.arguments.items():
            if name not in arguments:
                return deny(f"required argument missing: {name}")
            if allowed is not None and arguments[name] not in allowed:
                return deny(f"argument {name!r} is outside the permitted values")
        return Decision(
            True,
            "granted by policy",
            self.policy_version,
            capability=definition.capability,
            requires_approval=grant.requires_approval,
        )
