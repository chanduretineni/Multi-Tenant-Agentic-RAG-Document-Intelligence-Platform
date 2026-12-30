from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.auth.jwt_auth import issue_jwt
from app.config import Settings, get_settings
from app.core.context import auth_ctx
from app.main import create_app
from app.providers.embeddings.mock import MockEmbedder
from app.providers.llm.base import LLMDelta
from app.providers.llm.mock import MockLLM
from app.providers.rerank.mock import MockReranker
from tests.integration.retrieval_helpers import insert_doc, make_service, text_vec

pytestmark = pytest.mark.integration

LEAVE = "Leave policy: employees receive 25 days of annual leave."


def parse_sse_events(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    current_event: str | None = None
    current_data: str | None = None
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            if current_event is not None and current_data is not None:
                events.append((current_event, json.loads(current_data)))
                current_event = None
                current_data = None
            continue
        if line.startswith("event: "):
            current_event = line[len("event: ") :]
        elif line.startswith("data: "):
            current_data = line[len("data: ") :]
    if current_event is not None and current_data is not None:
        events.append((current_event, json.loads(current_data)))
    return events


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


@pytest.fixture
def lg_settings(test_db_urls: tuple[str, str]) -> Settings:
    url = test_db_urls[1].replace("postgresql+asyncpg", "postgresql", 1)
    # MockReranker scores are in [0, 1]: keep the calibrated cross-encoder gate out of the way.
    return get_settings().model_copy(
        update={"LANGGRAPH_DATABASE_URL": url, "REFUSAL_MIN_RERANK_SCORE": -100000.0}
    )


@pytest.fixture
async def checkpointer(lg_settings: Settings) -> AsyncIterator[Any]:
    async with open_checkpointer(lg_settings) as saver:
        await saver.setup()
        yield saver


@pytest.fixture
def llm() -> MockLLM:
    return MockLLM(ttft_ms=50, token_delay_ms=5)


@pytest.fixture
async def test_app(
    async_engine: AsyncEngine, checkpointer: Any, llm: MockLLM, lg_settings: Settings
) -> Any:
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sm)
    embedder = MockEmbedder(dim=lg_settings.EMBEDDING_DIM)
    reranker = MockReranker()
    app.state.embedder = embedder
    app.state.reranker = reranker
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


async def test_sse_event_order_and_metrics(test_app: Any, lg_settings: Settings) -> None:
    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=lg_settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "What is the annual leave policy?"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        events = parse_sse_events(resp.text)
        event_names = [e[0] for e in events]

        # Assert monotonic seq starting at 1
        seqs = [e[1]["seq"] for e in events]
        assert seqs == list(range(1, len(events) + 1))

        # Assert event sequence structure
        expected_prefix = [
            "thread",
            "node_start",
            "node_end",
            "node_start",
            "retrieval",
            "node_end",
            "node_start",
        ]
        assert event_names[: len(expected_prefix)] == expected_prefix

        # synthesize_and_validate emits tokens, citations, node_end, final, done
        assert "token" in event_names
        assert "citations" in event_names
        assert event_names[-3:] == ["node_end", "final", "done"]

        # Check node names
        node_starts = [e[1]["node"] for e in events if e[0] == "node_start"]
        assert node_starts == ["route_query", "execute_tools", "synthesize_and_validate"]

        # Check final event metrics
        final_event = [e[1] for e in events if e[0] == "final"][0]
        assert final_event["refused"] is False
        assert final_event["citations"] == [{"doc": "handbook", "page": 1}]
        metrics = final_event["metrics"]
        assert metrics["ttft_ms"] is not None
        assert metrics["ttft_ms"] >= 50.0
        assert metrics["total_ms"] > metrics["ttft_ms"]


async def test_refusal_ttft_is_none(test_app: Any, lg_settings: Settings) -> None:
    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=lg_settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "What is the weather in Paris?"},
            headers=headers,
        )
        assert resp.status_code == 200
        events = parse_sse_events(resp.text)
        final_event = [e[1] for e in events if e[0] == "final"][0]

        assert final_event["refused"] is True
        assert final_event["refusal_reason"] == "out_of_scope"
        assert final_event["metrics"]["ttft_ms"] is None


async def test_actionable_ticket_flow_and_conflict(
    test_app: Any, sync_engine: Engine, lg_settings: Settings
) -> None:
    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=lg_settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chat/stream",
            json={
                "message": "Please create a compliance ticket for the missing data retention policy"
            },
            headers=headers,
        )
        assert resp.status_code == 200
        events = parse_sse_events(resp.text)
        event_names = [e[0] for e in events]

        assert "approval_required" in event_names
        assert event_names[-1] == "done"

        approval_event = [e[1] for e in events if e[0] == "approval_required"][0]
        ticket_id = approval_event["ticket_id"]
        ticket_ref = approval_event["ticket_ref"]
        assert ticket_id is not None
        assert ticket_ref.startswith("TKT-")
        assert approval_event["action"] == "create_compliance_ticket"

        thread_id = [e[1]["thread_id"] for e in events if e[0] == "thread"][0]

        # Verify database has pending_ticket_id set on chat_threads
        with sync_engine.connect() as conn:
            row = conn.execute(
                text("SELECT pending_ticket_id FROM chat_threads WHERE thread_id = :t"),
                {"t": thread_id},
            ).one()
            assert str(row[0]) == str(ticket_id)

        # GET /api/v1/chat/{thread_id} shows awaiting_approval
        get_resp = await client.get(f"/api/v1/chat/{thread_id}", headers=headers)
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["status"] == "awaiting_approval"
        assert data["pending_ticket"] is not None
        assert data["pending_ticket"]["ticket_ref"] == ticket_ref

        # Second POST /chat/stream on the same thread returns 409 Conflict
        conf_resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "another message", "thread_id": thread_id},
            headers=headers,
        )
        assert conf_resp.status_code == 409
        assert conf_resp.json()["error"]["code"] == "conflict"


async def test_unauthenticated_returns_401_json(test_app: Any) -> None:
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "What is the annual leave policy?"},
        )
        assert resp.status_code == 401
        assert "application/json" in resp.headers["content-type"]
        assert resp.json()["error"]["code"] == "unauthorized"


async def test_mid_stream_disconnect_no_leaks_and_checkpoint_readable(
    test_app: Any, lg_settings: Settings
) -> None:
    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=lg_settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    tasks_before = {t for t in asyncio.all_tasks() if not t.done()}
    thread_id: str | None = None

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        async with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "What is the annual leave policy?"},
            headers=headers,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    payload = json.loads(line[len("data: ") :])
                    if "thread_id" in payload:
                        thread_id = payload["thread_id"]
                    if payload.get("node") == "synthesize_and_validate":
                        # Disconnect mid-stream
                        break

    # Allow asyncio loop to settle
    await asyncio.sleep(0.1)

    tasks_after = {t for t in asyncio.all_tasks() if not t.done()}
    leaked_tasks = tasks_after - tasks_before
    # Filtering current task
    current = asyncio.current_task()
    leaked_tasks = {t for t in leaked_tasks if t is not current}
    assert len(leaked_tasks) == 0, f"Leaked tasks detected: {leaked_tasks}"

    # Verify checkpoint is readable
    assert thread_id is not None
    state = await test_app.state.graph.aget_state({"configurable": {"thread_id": thread_id}})
    assert state is not None
    assert state.values.get("tenant_id") == "acme_corp"


class FailingLLM(MockLLM):
    async def stream_chat(
        self, messages: list[dict[str, Any]], max_tokens: int = 1024
    ) -> AsyncIterator[LLMDelta]:
        raise RuntimeError("LLM service unavailable")
        yield LLMDelta()  # pragma: no cover


async def test_llm_exception_emits_error_and_done(
    async_engine: AsyncEngine, checkpointer: Any, lg_settings: Settings
) -> None:
    failing_llm = FailingLLM(ttft_ms=0, token_delay_ms=0)
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sm)
    app.state.embedder = MockEmbedder(dim=lg_settings.EMBEDDING_DIM)
    app.state.reranker = MockReranker()
    app.state.llm = failing_llm
    app.state.checkpointer = checkpointer
    app.state.session_factory = sm
    deps = AgentDeps(
        llm=failing_llm,
        retrieval=make_service(async_engine),
        session_factory=sm,
        settings=lg_settings,
    )
    app.state.graph = build_graph(checkpointer, deps)

    token = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=lg_settings
    )
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/chat/stream",
            json={"message": "What is the annual leave policy?"},
            headers=headers,
        )
        assert resp.status_code == 200
        events = parse_sse_events(resp.text)
        event_names = [e[0] for e in events]

        assert "error" in event_names
        assert event_names[-1] == "done"
        error_event = [e[1] for e in events if e[0] == "error"][0]
        assert "LLM service unavailable" in error_event["message"]
