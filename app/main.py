from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.routers import debug
from app.auth.middleware import AuthContextMiddleware, RequestIdMiddleware
from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.logging_config import configure_logging


def create_app(
    session_factory: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
) -> FastAPI:
    settings = get_settings()
    configure_logging(settings)
    app = FastAPI(title="Multi-Tenant Agentic RAG Platform")
    register_exception_handlers(app)

    # add_middleware prepends: the last one added is outermost, so RequestId runs first.
    app.add_middleware(AuthContextMiddleware, session_factory=session_factory)
    app.add_middleware(RequestIdMiddleware)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    if settings.APP_ENV != "prod":
        app.include_router(debug.router)

    return app


app = create_app()
