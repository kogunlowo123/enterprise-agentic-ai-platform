from __future__ import annotations

import time
from typing import Any

import pytest

from authorization.grants import GrantError, GrantSigner, GrantVerifier
from enterprise_ai_contracts.records import ToolCapability

KEY = "k" * 48
ARGS = {"supplier_id": "S-1001", "status": "approved", "reason": "ok"}


def signer(key: str = KEY, ttl: int = 60) -> GrantSigner:
    return GrantSigner(key, issuer="platform", audience="tools", ttl_seconds=ttl)


def verifier(audience: str = "tools") -> GrantVerifier:
    return GrantVerifier(KEY, issuer="platform", audience=audience)


def mint(signer_: GrantSigner | None = None, **overrides: Any) -> str:
    params: dict[str, Any] = {
        "tenant_id": "acme",
        "principal_id": "alice",
        "workflow_id": "wf-1",
        "agent_id": "executor",
        "invocation_id": "inv-1",
        "tool": "set_status",
        "capability": ToolCapability.WRITE,
        "arguments": ARGS,
        "idempotency_key": "idem-1",
        "approval_id": "appr-1",
    }
    params.update(overrides)
    return (signer_ or signer()).mint(**params)


def test_grant_verifies_for_the_exact_call_it_was_issued_for() -> None:
    claims = verifier().verify(mint(), tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS)
    assert (claims.tenant_id, claims.sub, claims.invocation_id) == ("acme", "executor", "inv-1")
    assert claims.exp - claims.iat == 60


def test_grant_for_another_tool_is_rejected() -> None:
    with pytest.raises(GrantError, match="different tool"):
        verifier().verify(mint(), tool="export_all", capability=ToolCapability.WRITE, arguments=ARGS)


def test_grant_for_other_arguments_is_rejected() -> None:
    tampered = {**ARGS, "supplier_id": "S-9999"}
    with pytest.raises(GrantError, match="different arguments"):
        verifier().verify(mint(), tool="set_status", capability=ToolCapability.WRITE, arguments=tampered)


def test_read_grant_cannot_authorise_a_write() -> None:
    token = mint(capability=ToolCapability.READ, approval_id=None)
    with pytest.raises(GrantError, match="capability"):
        verifier().verify(token, tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS)


def test_write_grant_without_approval_reference_is_rejected() -> None:
    with pytest.raises(GrantError, match="approval"):
        verifier().verify(
            mint(approval_id=None), tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS
        )


def test_expired_grant_is_rejected() -> None:
    token = mint(now=time.time() - 600)
    with pytest.raises(GrantError):
        verifier().verify(token, tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS)


def test_grant_signed_with_another_key_or_for_another_audience_is_rejected() -> None:
    with pytest.raises(GrantError):
        verifier().verify(
            mint(signer("z" * 48)), tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS
        )
    with pytest.raises(GrantError):
        verifier("another-server").verify(
            mint(), tool="set_status", capability=ToolCapability.WRITE, arguments=ARGS
        )


def test_short_keys_are_rejected() -> None:
    with pytest.raises(ValueError):
        GrantSigner("short", issuer="p", audience="t", ttl_seconds=60)
    with pytest.raises(ValueError):
        GrantVerifier("short", issuer="p", audience="t")
