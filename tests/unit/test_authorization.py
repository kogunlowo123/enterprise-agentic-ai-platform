from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from authorization import PolicyError, ToolPolicy
from enterprise_ai_contracts.records import ToolCapability

POLICY_FILE = Path(__file__).resolve().parents[2] / "config" / "tool_policy.yaml"
WRITE = "supplier_directory_set_onboarding_status"
READ = "supplier_directory_get_supplier"
EXPORT = "supplier_directory_export_all"
WRITE_ARGS = {"supplier_id": "S-1001", "status": "approved", "reason": "ok"}


@pytest.fixture(scope="module")
def policy() -> ToolPolicy:
    return ToolPolicy.from_file(POLICY_FILE)


def test_granted_read_is_allowed_without_approval(policy: ToolPolicy) -> None:
    decision = policy.decide("researcher", READ, {"supplier_id": "S-1001"})
    assert decision.allowed and decision.capability is ToolCapability.READ and not decision.requires_approval


def test_granted_write_always_requires_approval(policy: ToolPolicy) -> None:
    decision = policy.decide("executor", WRITE, WRITE_ARGS)
    assert decision.allowed and decision.capability is ToolCapability.WRITE and decision.requires_approval


@pytest.mark.parametrize(
    ("agent", "tool", "arguments"),
    [
        ("researcher", WRITE, WRITE_ARGS),  # read-only agent, write tool
        ("researcher", EXPORT, {}),  # tool exists but is granted to no one
        ("executor", EXPORT, {}),
        ("reviewer", WRITE, WRITE_ARGS),
        ("planner", READ, {"supplier_id": "S-1001"}),  # agent with no grants
        ("unknown_agent", READ, {"supplier_id": "S-1001"}),
        ("researcher", "shell_exec", {"cmd": "id"}),  # undefined tool
        ("executor", WRITE, {**WRITE_ARGS, "status": "pending_review"}),  # value outside allow-list
        ("executor", WRITE, {**WRITE_ARGS, "tenant_id": "globex"}),  # unexpected argument
        ("executor", WRITE, {"supplier_id": "S-1001", "status": "approved"}),  # missing argument
        ("researcher", READ, {}),
    ],
)
def test_everything_else_is_denied(
    policy: ToolPolicy, agent: str, tool: str, arguments: dict[str, object]
) -> None:
    decision = policy.decide(agent, tool, arguments)
    assert not decision.allowed
    assert decision.reason


def test_export_tool_is_defined_but_granted_to_no_agent(policy: ToolPolicy) -> None:
    document = yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8"))
    assert EXPORT in document["tools"]
    for agent in document["agents"]:
        assert EXPORT not in policy.tools_for(agent)


def test_policy_with_write_grant_lacking_approval_does_not_load() -> None:
    text = """
version: 1
tools:
  t_write: {capability: write}
agents:
  executor:
    allow:
      - tool: t_write
"""
    with pytest.raises(PolicyError, match="requires_approval"):
        ToolPolicy.from_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\ntools: {}\nagents: {a: {allow: [{tool: missing}]}}",
        "version: 1\ntools: {t: {capability: admin}}\nagents: {}",
        "version: 1\ntools: {t: {capability: read}}\nagents: {a: {allow: [{tool: t}, {tool: t}]}}",
        "version: 1\ntools: {t: {capability: read}}\nagents: {}\nextra: true",
        "not: [valid",
    ],
)
def test_invalid_policy_documents_do_not_load(text: str) -> None:
    with pytest.raises(PolicyError):
        ToolPolicy.from_text(text)


def test_policy_version_changes_with_content() -> None:
    base = "version: 1\ntools: {t: {capability: read}}\nagents: {a: {allow: [{tool: t}]}}"
    assert ToolPolicy.from_text(base).policy_version != ToolPolicy.from_text(base + "\n# edit").policy_version
