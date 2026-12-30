from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import structlog
from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.auth.api_keys import GeneratedApiKey, generate_api_key, resolve_api_key
from app.auth.deps import require_auth, require_roles
from app.auth.jwt_auth import issue_jwt, verify_jwt
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, get_auth_context
from app.main import create_app

pytestmark = pytest.mark.integration

TENANT = "acme_corp"


def _store_key(
    engine: Engine,
    *,
    roles: list[str],
    sub: str = "alice",
    ttl: timedelta | None = None,
    revoked: bool = False,
    expires_at: datetime | None = None,
) -> GeneratedApiKey:
    key = generate_api_key(TENANT, sub, roles, ttl)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name) VALUES (:t, :t) ON CONFLICT DO NOTHING"),
            {"t": TENANT},
        )
        conn.execute(
            text(
                "INSERT INTO api_keys (tenant_id, sub, roles, key_prefix, key_hash, expires_at, "
                "revoked_at) VALUES (:t, :s, :r, :p, :h, :e, :v)"
            ),
            {
                "t": TENANT,
                "s": sub,
                "r": roles,
                "p": key.key_prefix,
                "h": key.key_hash,
                "e": expires_at or key.expires_at,
                "v": datetime.now(UTC) if revoked else None,
            },
        )
    return key


def _jwt(roles: list[str], sub: str = "alice") -> str:
    return issue_jwt(sub=sub, tenant_id=TENANT, roles=roles, ttl_minutes=5, settings=get_settings())


@pytest.fixture
def app(async_engine: AsyncEngine) -> FastAPI:
    sessions = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sessions)

    @app.get("/api/v1/stream-probe")
    async def stream_probe(_: AuthContext = Depends(require_auth)) -> StreamingResponse:  # noqa: B008
        async def gen() -> AsyncIterator[str]:
            for _i in range(3):
                await asyncio.sleep(0)
                yield f"{get_auth_context().tenant_id}\n"

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/api/v1/admin-probe")
    async def admin_probe(_: AuthContext = Depends(require_roles("hr_admin"))) -> dict[str, str]:  # noqa: B008
        return {"ok": "yes"}

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_public_path_needs_no_credentials(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers["x-request-id"]


async def test_no_credentials_is_401_with_envelope(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/whoami", headers={"X-Request-ID": "req-abc"})
    assert resp.status_code == 401
    assert resp.json() == {
        "error": {
            "code": "unauthorized",
            "message": "Provide exactly one credential",
            "request_id": "req-abc",
        }
    }
    assert resp.headers["x-request-id"] == "req-abc"


async def test_both_credentials_is_401(client: httpx.AsyncClient, sync_engine: Engine) -> None:
    key = _store_key(sync_engine, roles=["employee"])
    resp = await client.get(
        "/api/v1/whoami",
        headers={"Authorization": f"Bearer {_jwt(['employee'])}", "X-API-Key": key.plaintext},
    )
    assert resp.status_code == 401


async def test_valid_jwt_resolves_context(client: httpx.AsyncClient) -> None:
    resp = await client.get(
        "/api/v1/whoami", headers={"Authorization": f"Bearer {_jwt(['employee', 'legal'])}"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"sub": "alice", "tenant_id": TENANT, "roles": ["employee", "legal"]}


@pytest.mark.parametrize("header", ["Bearer not-a-jwt", "Basic abc", "Bearer ", "Bearer"])
async def test_bad_authorization_header_is_401(client: httpx.AsyncClient, header: str) -> None:
    resp = await client.get("/api/v1/whoami", headers={"Authorization": header})
    assert resp.status_code == 401


async def test_valid_api_key_resolves_context(
    client: httpx.AsyncClient, sync_engine: Engine
) -> None:
    key = _store_key(sync_engine, roles=["employee", "legal"], ttl=timedelta(days=1))
    resp = await client.get("/api/v1/whoami", headers={"X-API-Key": key.plaintext})
    assert resp.status_code == 200
    assert resp.json() == {"sub": "alice", "tenant_id": TENANT, "roles": ["employee", "legal"]}


async def test_revoked_key_is_401(client: httpx.AsyncClient, sync_engine: Engine) -> None:
    key = _store_key(sync_engine, roles=["employee"], revoked=True)
    resp = await client.get("/api/v1/whoami", headers={"X-API-Key": key.plaintext})
    assert resp.status_code == 401


async def test_expired_key_is_401(client: httpx.AsyncClient, sync_engine: Engine) -> None:
    key = _store_key(
        sync_engine, roles=["employee"], expires_at=datetime.now(UTC) - timedelta(seconds=1)
    )
    resp = await client.get("/api/v1/whoami", headers={"X-API-Key": key.plaintext})
    assert resp.status_code == 401


async def test_unknown_prefix_and_wrong_secret_are_401(
    client: httpx.AsyncClient, sync_engine: Engine
) -> None:
    key = _store_key(sync_engine, roles=["employee"])
    tampered = key.plaintext[:-1] + ("A" if key.plaintext[-1] != "A" else "B")
    unknown = "rk_" + "Z" * 8 + "_" + "a" * 43
    for bad in (tampered, unknown, "garbage"):
        resp = await client.get("/api/v1/whoami", headers={"X-API-Key": bad})
        assert resp.status_code == 401


async def test_jwt_and_api_key_yield_equal_auth_context(
    async_engine: AsyncEngine, sync_engine: Engine
) -> None:
    roles = ["employee", "legal"]
    key = _store_key(sync_engine, roles=roles)
    from_jwt = verify_jwt(_jwt(roles), get_settings())
    async with async_sessionmaker(async_engine)() as session:
        from_key = await resolve_api_key(session, key.plaintext)
    assert from_jwt == from_key


async def test_context_var_reset_after_request(client: httpx.AsyncClient) -> None:
    resp = await client.get(
        "/api/v1/whoami", headers={"Authorization": f"Bearer {_jwt(['employee'])}"}
    )
    assert resp.status_code == 200
    assert auth_ctx.get() is None
    bound = structlog.contextvars.get_contextvars()
    assert "tenant_id" not in bound and "sub" not in bound and "request_id" not in bound


async def test_context_var_reset_when_downstream_raises(client: httpx.AsyncClient) -> None:
    resp = await client.get(
        "/api/v1/admin-probe", headers={"Authorization": f"Bearer {_jwt(['employee'])}"}
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "forbidden"
    assert auth_ctx.get() is None


async def test_require_roles_allows_matching_role(client: httpx.AsyncClient) -> None:
    resp = await client.get(
        "/api/v1/admin-probe", headers={"Authorization": f"Bearer {_jwt(['hr_admin'])}"}
    )
    assert resp.status_code == 200


async def test_streaming_response_still_sees_context(client: httpx.AsyncClient) -> None:
    async with client.stream(
        "GET", "/api/v1/stream-probe", headers={"Authorization": f"Bearer {_jwt(['employee'])}"}
    ) as resp:
        assert resp.status_code == 200
        body = "".join([chunk async for chunk in resp.aiter_text()])
    assert body == f"{TENANT}\n" * 3
    assert auth_ctx.get() is None
