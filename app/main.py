from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpointer import create_checkpointer, create_checkpointer_pool
from app.agent.graph import AgentDeps, build_graph
from app.api.routers import chat, debug, documents, health, jobs, retrieval
from app.auth.middleware import AuthContextMiddleware, RequestIdMiddleware
from app.cache.rate_limiter import TokenBucketLimiter
from app.cache.redis_client import get_async_redis
from app.cache.retrieval_cache import RetrievalCache
from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.db.session_async import get_async_engine, get_async_sessionmaker, get_session
from app.logging_config import configure_logging
from app.observability.tracing import build_tracer, get_tracer, set_tracer
from app.providers.factory import build_embedder, build_llm, build_reranker
from app.providers.startup_checks import (
    verify_embedding_dim_async,
    verify_embedding_model_consistency_async,
    verify_pgvector_version_async,
)
from app.retrieval.service import RetrievalService, repo_factory_from_sessionmaker


def create_app(
    session_factory: Callable[[], async_sessionmaker[AsyncSession]] | None = None,
) -> FastAPI:
    settings = get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.startup_checks_ok = False
        set_tracer(build_tracer(settings))
        app.state.tracer = get_tracer()
        embedder = build_embedder(settings)
        app.state.embedder = embedder
        reranker = build_reranker(settings)
        app.state.reranker = reranker
        llm = build_llm(settings)
        app.state.llm = llm
        redis_client = get_async_redis(settings)
        retrieval_cache = RetrievalCache(redis_client, settings)
        app.state.retrieval_cache = retrieval_cache
        app.state.redis = redis_client
        app.state.rate_limiter = TokenBucketLimiter(redis_client, settings)

        if session_factory is not None:
            sm = session_factory()
            engine = sm.kw["bind"]
        else:
            sm = get_async_sessionmaker()
            engine = get_async_engine()

        app.state.session_factory = sm
        retrieval = RetrievalService(
            embedder=embedder,
            reranker=reranker,
            repo_factory=repo_factory_from_sessionmaker(sm),
            cache=retrieval_cache,
            settings=settings,
        )
        deps = AgentDeps(
            llm=llm,
            retrieval=retrieval,
            session_factory=sm,
            settings=settings,
            cache=retrieval_cache,
        )

        cp_pool = create_checkpointer_pool(settings)
        await cp_pool.open()
        checkpointer = create_checkpointer(cp_pool, settings)
        app.state.checkpointer = checkpointer
        app.state.graph = build_graph(checkpointer, deps)

        try:
            async with engine.connect() as conn:
                await verify_pgvector_version_async(conn, settings.PGVECTOR_RECOMMENDED_VERSION)
                await verify_embedding_dim_async(embedder, conn, settings)
                await verify_embedding_model_consistency_async(
                    conn, embedder, strict=settings.STRICT_EMBEDDING_MODEL
                )
            app.state.startup_checks_ok = True
            yield
        finally:
            with suppress(Exception):
                await asyncio.wait_for(asyncio.to_thread(get_tracer().flush), timeout=5.0)
            await cp_pool.close()
            await redis_client.aclose()
            if session_factory is None:
                await engine.dispose()

    app = FastAPI(title="Multi-Tenant Agentic RAG Platform", lifespan=lifespan)
    register_exception_handlers(app)

    if session_factory is not None:

        async def _override_get_session() -> AsyncIterator[AsyncSession]:
            sm = session_factory()
            async with sm() as session:
                yield session

        app.dependency_overrides[get_session] = _override_get_session

    # add_middleware prepends: the last one added is outermost, so RequestId runs first.
    app.add_middleware(AuthContextMiddleware, session_factory=session_factory)
    app.add_middleware(RequestIdMiddleware)

    app.include_router(health.router)
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(jobs.router, prefix="/api/v1")
    app.include_router(retrieval.router, prefix="/api/v1")
    app.include_router(chat.router, prefix="/api/v1")

    if settings.APP_ENV != "prod":
        app.include_router(debug.router)

    return app


app = create_app()
