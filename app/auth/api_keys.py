from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.context import ROLE_PATTERN, AuthContext
from app.core.errors import Unauthenticated
from app.db.models import ApiKey

# rk_<prefix8>_<secret43>; fixed lengths keep parsing unambiguous even though the
# urlsafe alphabet itself contains "_".
_KEY_PATTERN = re.compile(r"^rk_([A-Za-z0-9_-]{8})_([A-Za-z0-9_-]{43})$")
_DUMMY_HASH = bytes(32)


@dataclass(frozen=True)
class GeneratedApiKey:
    plaintext: str  # shown once, never stored
    tenant_id: str
    sub: str
    roles: list[str]
    key_prefix: str
    key_hash: bytes
    expires_at: datetime | None


def hash_api_key(raw_key: str, hmac_secret: str) -> bytes:
    return hmac.new(hmac_secret.encode(), raw_key.encode(), hashlib.sha256).digest()


def parse_api_key_prefix(raw_key: str) -> str | None:
    match = _KEY_PATTERN.match(raw_key)
    return match.group(1) if match else None


def generate_api_key(
    tenant_id: str,
    sub: str,
    roles: Iterable[str],
    ttl: timedelta | None,
    settings: Settings | None = None,
) -> GeneratedApiKey:
    settings = settings or get_settings()
    role_list = list(roles)
    if not role_list or not all(ROLE_PATTERN.match(r) for r in role_list):
        raise ValueError("roles must be non-empty and match ^[a-z_]{2,32}$")
    prefix = secrets.token_urlsafe(6)  # 8 chars
    secret = secrets.token_urlsafe(32)  # 43 chars
    plaintext = f"rk_{prefix}_{secret}"
    return GeneratedApiKey(
        plaintext=plaintext,
        tenant_id=tenant_id,
        sub=sub,
        roles=role_list,
        key_prefix=prefix,
        key_hash=hash_api_key(plaintext, settings.API_KEY_HMAC_SECRET),
        expires_at=datetime.now(UTC) + ttl if ttl is not None else None,
    )


async def resolve_api_key(
    session: AsyncSession, raw_key: str, settings: Settings | None = None
) -> AuthContext:
    settings = settings or get_settings()
    candidate = hash_api_key(raw_key, settings.API_KEY_HMAC_SECRET)
    prefix = parse_api_key_prefix(raw_key)

    row: ApiKey | None = None
    if prefix is not None:
        row = (
            await session.execute(select(ApiKey).where(ApiKey.key_prefix == prefix))
        ).scalar_one_or_none()

    # Always run exactly one constant-time compare, against a dummy hash when the key is
    # malformed or the prefix is unknown, so response timing does not reveal prefix validity.
    stored = row.key_hash if row is not None else _DUMMY_HASH
    matches = hmac.compare_digest(stored, candidate)

    if row is None or not matches:
        raise Unauthenticated("Invalid API key")
    now = datetime.now(UTC)
    if row.revoked_at is not None or (row.expires_at is not None and row.expires_at <= now):
        raise Unauthenticated("Invalid API key")
    return AuthContext(sub=row.sub, tenant_id=row.tenant_id, roles=frozenset(row.roles))
