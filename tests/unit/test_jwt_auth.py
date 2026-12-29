from __future__ import annotations

import base64
import json
import time
from typing import Any

import jwt
import pytest

from app.auth.jwt_auth import issue_jwt, verify_jwt
from app.config import Settings
from app.core.context import AuthContext
from app.core.errors import Unauthenticated

pytestmark = pytest.mark.unit

SECRET = "s" * 64
SETTINGS = Settings(JWT_SECRET=SECRET, JWT_ISSUER="rag-platform", _env_file=None)  # type: ignore[call-arg]


def _claims(**overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "sub": "alice",
        "tenant_id": "acme_corp",
        "roles": ["employee", "legal"],
        "iss": "rag-platform",
        "exp": int(time.time()) + 300,
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _token(secret: str = SECRET, algorithm: str = "HS256", **overrides: Any) -> str:
    return jwt.encode(_claims(**overrides), secret, algorithm=algorithm)


def test_valid_token_yields_auth_context() -> None:
    ctx = verify_jwt(_token(), SETTINGS)
    assert ctx == AuthContext(
        sub="alice", tenant_id="acme_corp", roles=frozenset({"employee", "legal"})
    )


def test_issue_jwt_roundtrip() -> None:
    token = issue_jwt(
        sub="bob", tenant_id="globex", roles=["employee"], ttl_minutes=5, settings=SETTINGS
    )
    assert verify_jwt(token, SETTINGS).tenant_id == "globex"


def test_expired_token_rejected_with_zero_leeway() -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(exp=int(time.time()) - 1), SETTINGS)


def test_missing_exp_rejected() -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(exp=None), SETTINGS)


@pytest.mark.parametrize("claim", ["sub", "tenant_id", "roles"])
def test_missing_required_claim_rejected(claim: str) -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(**{claim: None}), SETTINGS)


def test_wrong_secret_rejected() -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(secret="x" * 40), SETTINGS)


def test_alg_none_rejected() -> None:
    def b64(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(_claims())}."
    with pytest.raises(Unauthenticated):
        verify_jwt(token, SETTINGS)


def test_non_hs256_algorithm_rejected() -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(algorithm="HS512"), SETTINGS)


def test_wrong_or_missing_issuer_rejected() -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(iss="evil"), SETTINGS)
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(iss=None), SETTINGS)


@pytest.mark.parametrize(
    "roles",
    [[], "employee", ["Employee"], ["x"], ["has-dash"], ["a" * 33], [1], ["employee", ""]],
)
def test_invalid_roles_rejected(roles: Any) -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(roles=roles), SETTINGS)


@pytest.mark.parametrize("tenant_id", ["", "Acme Corp", "ab", 5])
def test_invalid_tenant_rejected(tenant_id: Any) -> None:
    with pytest.raises(Unauthenticated):
        verify_jwt(_token(tenant_id=tenant_id), SETTINGS)
