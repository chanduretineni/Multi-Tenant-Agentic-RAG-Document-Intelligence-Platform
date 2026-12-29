from __future__ import annotations

import re
from contextvars import ContextVar, Token
from dataclasses import dataclass

from app.core.errors import Unauthenticated

ROLE_PATTERN = re.compile(r"^[a-z_]{2,32}$")


@dataclass(frozen=True)
class AuthContext:
    sub: str
    tenant_id: str
    roles: frozenset[str]


auth_ctx: ContextVar[AuthContext | None] = ContextVar("auth_ctx", default=None)


def get_auth_context() -> AuthContext:
    ctx = auth_ctx.get()
    if ctx is None:
        raise Unauthenticated()
    return ctx


def set_auth_context(ctx: AuthContext) -> Token[AuthContext | None]:
    return auth_ctx.set(ctx)
