from __future__ import annotations

import base64
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from enterprise_ai_contracts.records import Principal
from identity import AuthenticationError, Hs256TokenVerifier, JwksTokenVerifier, mint_local_token

SECRET = "s" * 48
ISSUER = "https://idp.test.invalid/"
AUDIENCE = "platform"
ALICE = Principal(principal_id="alice", tenant_id="acme", roles=frozenset({"workflow.submit"}))


def verifier() -> Hs256TokenVerifier:
    return Hs256TokenVerifier(SECRET, issuer=ISSUER, audience=AUDIENCE)


def test_valid_token_resolves_principal_from_claims() -> None:
    token = mint_local_token(SECRET, ALICE, issuer=ISSUER, audience=AUDIENCE)
    assert verifier().verify(token) == ALICE


def test_short_secret_is_rejected_at_construction() -> None:
    with pytest.raises(ValueError):
        Hs256TokenVerifier("short", issuer=ISSUER, audience=AUDIENCE)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"issuer": "https://evil.invalid/", "audience": AUDIENCE},
        {"issuer": ISSUER, "audience": "another-service"},
        {"issuer": ISSUER, "audience": AUDIENCE, "now": time.time() - 7200},
    ],
)
def test_wrong_issuer_audience_or_expired_is_rejected(kwargs: dict[str, object]) -> None:
    token = mint_local_token(SECRET, ALICE, **kwargs)  # type: ignore[arg-type]
    with pytest.raises(AuthenticationError):
        verifier().verify(token)


def test_token_signed_with_another_key_is_rejected() -> None:
    token = mint_local_token("x" * 48, ALICE, issuer=ISSUER, audience=AUDIENCE)
    with pytest.raises(AuthenticationError):
        verifier().verify(token)


def test_unsigned_token_is_rejected() -> None:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    now = int(time.time())
    claims = {"sub": "alice", "tenant": "acme", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 60}
    forged = f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(claims)}."
    with pytest.raises(AuthenticationError):
        verifier().verify(forged)


@pytest.mark.parametrize("missing", ["tenant", "exp", "sub"])
def test_token_missing_a_required_claim_is_rejected(missing: str) -> None:
    now = int(time.time())
    claims = {"sub": "alice", "tenant": "acme", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 60}
    claims.pop(missing)
    with pytest.raises(AuthenticationError):
        verifier().verify(jwt.encode(claims, SECRET, algorithm="HS256"))


def test_malformed_roles_or_tenant_claims_are_rejected() -> None:
    now = int(time.time())
    base = {"sub": "alice", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 60}
    for extra in ({"tenant": "acme", "roles": "approval.decide"}, {"tenant": "Not Valid"}):
        with pytest.raises(AuthenticationError):
            verifier().verify(jwt.encode({**base, **extra}, SECRET, algorithm="HS256"))


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _claims() -> dict[str, object]:
    now = int(time.time())
    return {
        "sub": "alice",
        "tenant": "acme",
        "roles": ["workflow.submit"],
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 60,
    }


def test_jwks_verifier_accepts_token_signed_by_the_provider_key(rsa_key: rsa.RSAPrivateKey) -> None:
    oidc = JwksTokenVerifier(issuer=ISSUER, audience=AUDIENCE, key_resolver=lambda _t: rsa_key.public_key())
    assert oidc.verify(jwt.encode(_claims(), rsa_key, algorithm="RS256")) == ALICE


def test_jwks_verifier_rejects_token_signed_by_another_key(rsa_key: rsa.RSAPrivateKey) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    oidc = JwksTokenVerifier(issuer=ISSUER, audience=AUDIENCE, key_resolver=lambda _t: rsa_key.public_key())
    with pytest.raises(AuthenticationError):
        oidc.verify(jwt.encode(_claims(), other, algorithm="RS256"))


def test_jwks_verifier_rejects_hmac_token_keyed_with_the_public_key(rsa_key: rsa.RSAPrivateKey) -> None:
    """Algorithm confusion: an HS256 token keyed with the public key must not verify."""
    public_pem = rsa_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = {"alg": "HS256", "typ": "JWT"}
    import hashlib
    import hmac

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    signing_input = f"{b64(json.dumps(header).encode())}.{b64(json.dumps(_claims()).encode())}"
    signature = hmac.new(public_pem, signing_input.encode(), hashlib.sha256).digest()
    forged = f"{signing_input}.{b64(signature)}"
    oidc = JwksTokenVerifier(issuer=ISSUER, audience=AUDIENCE, key_resolver=lambda _t: rsa_key.public_key())
    with pytest.raises(AuthenticationError):
        oidc.verify(forged)
