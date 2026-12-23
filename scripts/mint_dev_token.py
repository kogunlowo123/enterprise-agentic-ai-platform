"""Mint a bearer token for a synthetic persona of the local profile.

The token is signed with the local HS256 secret from the environment
(``EAIP_AUTH_HS256_SECRET``). This exists only for local runs and tests; the
production profile verifies tokens issued by an external identity provider.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "packages")]

from enterprise_ai_contracts.records import Principal  # noqa: E402
from identity import (  # noqa: E402
    ROLE_APPROVAL_DECIDE,
    ROLE_AUDIT_READ,
    ROLE_PLATFORM_AUDIT,
    ROLE_WORKFLOW_READ,
    ROLE_WORKFLOW_SUBMIT,
    mint_local_token,
)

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


def token_for(persona: str, *, ttl_seconds: int = 3600) -> str:
    secret = os.environ.get("EAIP_AUTH_HS256_SECRET")
    if not secret:
        raise SystemExit("EAIP_AUTH_HS256_SECRET is not set")
    return mint_local_token(
        secret,
        PERSONAS[persona],
        issuer=os.environ.get("EAIP_AUTH_ISSUER", "https://idp.local.invalid/"),
        audience=os.environ.get("EAIP_AUTH_AUDIENCE", "enterprise-agentic-ai-platform"),
        ttl_seconds=ttl_seconds,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("persona", choices=sorted(PERSONAS))
    parser.add_argument("--ttl-seconds", type=int, default=3600)
    args = parser.parse_args()
    print(token_for(args.persona, ttl_seconds=args.ttl_seconds))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
