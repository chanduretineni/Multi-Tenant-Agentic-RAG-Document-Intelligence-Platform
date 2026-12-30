from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.core.context import AuthContext, get_auth_context
from app.core.errors import Forbidden


async def require_auth() -> AuthContext:
    return get_auth_context()


def require_roles(*allowed: str) -> Callable[[], Awaitable[AuthContext]]:
    allowed_roles = frozenset(allowed)

    async def dependency() -> AuthContext:
        ctx = get_auth_context()
        if not ctx.roles & allowed_roles:
            raise Forbidden()
        return ctx

    return dependency
