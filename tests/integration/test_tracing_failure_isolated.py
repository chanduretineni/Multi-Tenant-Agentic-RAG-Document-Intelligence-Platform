from __future__ import annotations

import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.auth.jwt_auth import issue_jwt
from app.config import Settings, get_settings
from app.core.context import auth_ctx
from app.main import create_app
from app.observability.tracing import LangfuseTracer, NoopTracer, Tracer, set_tracer
from app.providers.embeddings.mock import MockEmbedder
from app.providers.llm.mock import MockLLM
from app.providers.rerank.mock import MockReranker
from tests.integration.retrieval_helpers import insert_doc, make_service, text_vec
from tests.integration.test_sse_stream import parse_sse_events

pytestmark = pytest.mark.integration

LEAVE = "Leave policy: employees receive 25 days of annual leave."
EXTRA_LATENCY_CEILING_S = 1.0


class RaisingTracer:
    """A tracer implementation that is completely broken."""

    @contextmanager
    def _boom(self) -> Iterator[Any]:
        raise RuntimeError("tracer exploded")
        yield  # pragma: no cover

    def trace(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def span(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def generation(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def score(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("tracer exploded")

    def flush(self) -> None:
        raise RuntimeError("tracer exploded")


@pytest.fixture(autouse=True)
def _seed(sync_engine: Engine) -> Iterator[None]:
    insert_doc(
        sync_engine,
        tenant="acme_corp",
        slug="handbook",
        roles=["employee", "hr_admin"],
        chunks=[(LEAVE, text_vec(LEAVE))],
    )
    yield
    auth_ctx.set(None)
    set_tracer(NoopTracer())


@pytest.fixture
def lg_settings(test_db_urls: tuple[str, str]) -> Settings:
    url = test_db_urls[1].replace("postgresql+asyncpg", "postgresql", 1)
    return get_settings().model_copy(update={"LANGGRAPH_DATABASE_URL": url})


@pytest.fixture
async def checkpointer(lg_settings: Settings) -> AsyncIterator[Any]:
    async with open_checkpointer(lg_settings) as saver:
        await saver.setup()
        yield saver


@pytest.fixture
async def test_app(async_engine: AsyncEngine, checkpointer: Any, lg_settings: Settings) -> Any:
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    llm = MockLLM(ttft_ms=20, token_delay_ms=1)
    app = create_app(session_factory=lambda: sm)
    app.state.embedder = MockEmbedder(dim=lg_settings.EMBEDDING_DIM)
    app.state.reranker = MockReranker()
    app.state.llm = llm
    app.state.checkpointer = checkpointer
    app.state.session_factory = sm
    deps = AgentDeps(
        llm=llm,
        retrieval=make_service(async_engine),
        session_factory=sm,
        settings=lg_settings,
    )
    app.state.graph = build_graph(checkpointer, deps)
    return app


async def _chat(app: Any, settings: Settings) -> tuple[float, dict[str, Any]]:
    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=settings
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        started = time.perf_counter()
        resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "What is the annual leave policy?"},
            headers={"Authorization": f"Bearer {token}"},
        )
        elapsed = time.perf_counter() - started
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    names = [e[0] for e in events]
    assert "error" not in names
    assert names[-2:] == ["final", "done"]
    final = next(data for name, data in events if name == "final")
    assert final["refused"] is False
    return elapsed, final


async def _baseline(app: Any, settings: Settings) -> float:
    set_tracer(NoopTracer())
    await _chat(app, settings)  # warm-up
    return (await _chat(app, settings))[0]


async def _assert_isolated(app: Any, settings: Settings, tracer: Tracer) -> None:
    baseline = await _baseline(app, settings)
    set_tracer(tracer)
    elapsed, final = await _chat(app, settings)
    assert final["citations"] == [{"doc": "handbook", "page": 1}]
    assert elapsed - baseline < EXTRA_LATENCY_CEILING_S


async def test_raising_tracer_does_not_break_request(test_app: Any, lg_settings: Settings) -> None:
    await _assert_isolated(test_app, lg_settings, RaisingTracer())


async def test_unreachable_langfuse_host_does_not_break_request(
    test_app: Any, lg_settings: Settings
) -> None:
    # Connection refused on a closed local port: the SDK exports from a background thread.
    tracer = LangfuseTracer("pk-lf-test", "sk-lf-test", "http://127.0.0.1:9")
    try:
        await _assert_isolated(test_app, lg_settings, tracer)
    finally:
        set_tracer(NoopTracer())
        tracer._client.shutdown()  # stop the SDK's retry threads so the interpreter can exit
