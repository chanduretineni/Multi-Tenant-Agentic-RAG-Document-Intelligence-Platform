"""Pure ASGI middlewares.

Deliberately NOT BaseHTTPMiddleware: it runs the downstream app in a separate task, which breaks
ContextVar propagation/reset and interferes with streaming responses.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.api_keys import resolve_api_key
from app.auth.jwt_auth import verify_jwt
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import Unauthenticated
from app.db.session_async import get_async_sessionmaker
from app.logging_config import bind_request_context, clear_request_context

logger = structlog.get_logger(__name__)

PUBLIC_PATHS = frozenset({"/healthz", "/readyz", "/docs", "/openapi.json"})
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _header_values(scope: Scope, name: bytes) -> list[str]:
    return [value.decode("latin-1") for key, value in scope["headers"] if key == name]


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        supplied = _header_values(scope, b"x-request-id")
        request_id = (
            supplied[0]
            if len(supplied) == 1 and _REQUEST_ID_PATTERN.match(supplied[0])
            else uuid.uuid4().hex
        )
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["t0"] = time.perf_counter()
        bind_request_context(request_id=request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            clear_request_context()


class AuthContextMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        session_factory: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
    ) -> None:
        self.app = app
        self._session_factory = session_factory or get_async_sessionmaker

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # fail closed: no unauthenticated websockets
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        try:
            ctx = await self._authenticate(scope)
        except Unauthenticated as exc:
            logger.warning("auth_failed", reason=exc.message, path=scope["path"])
            await self._reject(scope, receive, send, exc)
            return

        token = set_auth_context(ctx)
        structlog.contextvars.bind_contextvars(tenant_id=ctx.tenant_id, sub=ctx.sub)
        try:
            await self.app(scope, receive, send)
        finally:
            auth_ctx.reset(token)
            structlog.contextvars.unbind_contextvars("tenant_id", "sub")

    async def _authenticate(self, scope: Scope) -> AuthContext:
        authorization = _header_values(scope, b"authorization")
        api_keys = _header_values(scope, b"x-api-key")
        if len(authorization) + len(api_keys) != 1:
            raise Unauthenticated("Provide exactly one credential")

        if authorization:
            scheme, _, token = authorization[0].partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise Unauthenticated("Invalid authorization header")
            return verify_jwt(token.strip(), get_settings())

        async with self._session_factory()() as session:
            return await resolve_api_key(session, api_keys[0])

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, exc: Unauthenticated) -> None:
        request_id = scope.get("state", {}).get("request_id", "unknown")
        response = JSONResponse(
            {"error": {"code": exc.code, "message": exc.message, "request_id": request_id}},
            status_code=exc.http_status,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)
