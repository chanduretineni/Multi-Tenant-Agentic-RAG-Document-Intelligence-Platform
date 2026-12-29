from __future__ import annotations

from fastapi import FastAPI

from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.logging_config import configure_logging


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)
    app = FastAPI(title="Multi-Tenant Agentic RAG Platform")
    register_exception_handlers(app)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
