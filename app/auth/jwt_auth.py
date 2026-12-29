from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from app.config import Settings
from app.core.context import ROLE_PATTERN, AuthContext
from app.core.errors import Unauthenticated

_TENANT_PATTERN = re.compile(r"^[a-z0-9_]{3,64}$")
_REQUIRED_CLAIMS = ["exp", "sub", "tenant_id", "roles"]


def verify_jwt(token: str, settings: Settings) -> AuthContext:
    """Decode and validate a JWT; any failure raises Unauthenticated (fail closed)."""
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=["HS256"],
            options={"require": _REQUIRED_CLAIMS},
            issuer=settings.JWT_ISSUER,
            leeway=0,
        )
    except jwt.PyJWTError as exc:
        raise Unauthenticated("Invalid or expired token") from exc

    sub = claims["sub"]
    tenant_id = claims["tenant_id"]
    roles = claims["roles"]
    if not isinstance(sub, str) or not sub:
        raise Unauthenticated("Invalid token claims")
    if not isinstance(tenant_id, str) or not _TENANT_PATTERN.match(tenant_id):
        raise Unauthenticated("Invalid token claims")
    if (
        not isinstance(roles, list)
        or not roles
        or not all(isinstance(r, str) and ROLE_PATTERN.match(r) for r in roles)
    ):
        raise Unauthenticated("Invalid token claims")
    return AuthContext(sub=sub, tenant_id=tenant_id, roles=frozenset(roles))


def issue_jwt(
    *,
    sub: str,
    tenant_id: str,
    roles: Iterable[str],
    ttl_minutes: int,
    settings: Settings,
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": sub,
        "tenant_id": tenant_id,
        "roles": sorted(roles),
        "iss": settings.JWT_ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=ttl_minutes),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")
