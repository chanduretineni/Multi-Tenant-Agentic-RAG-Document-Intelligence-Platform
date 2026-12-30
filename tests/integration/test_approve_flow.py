from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.auth.jwt_auth import issue_jwt
from app.cache.redis_client import get_async_redis
from app.config import Settings, get_settings
from app.core.context import auth_ctx
from app.main import create_app
from app.providers.embeddings.mock import MockEmbedder
from app.providers.llm.mock import MockLLM
from app.providers.rerank.mock import MockReranker
from tests.integration.retrieval_helpers import ensure_tenant, insert_doc, make_service, text_vec
from tests.integration.test_sse_stream import parse_sse_events

pytestmark = pytest.mark.integration

LEAVE = "Leave policy: employees receive 25 days of annual leave."
TICKET_MSG = "Please create a compliance ticket for the missing data retention policy"


@pytest.fixture(autouse=True)
def _seed(sync_engine: Engine) -> Iterator[None]:
    insert_doc(
        sync_engine,
        tenant="acme_corp",
        slug="handbook",
        roles=["employee", "hr_admin", "legal"],
        chunks=[(LEAVE, text_vec(LEAVE))],
    )
    ensure_tenant(sync_engine, "globex_inc")
    yield
    auth_ctx.set(None)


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
async def test_app(
    async_engine: AsyncEngine, checkpointer: Any, lg_settings: Settings
) -> AsyncIterator[Any]:
    llm = MockLLM(ttft_ms=0, token_delay_ms=0)
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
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
    redis_client = get_async_redis(lg_settings)
    app.state.redis = redis_client
    yield app
    await redis_client.aclose()


@pytest.fixture
async def client(test_app: Any) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as c:
        yield c


def auth(settings: Settings, sub: str, tenant: str, roles: list[str]) -> dict[str, str]:
    token = issue_jwt(sub=sub, tenant_id=tenant, roles=roles, ttl_minutes=30, settings=settings)
    return {"Authorization": f"Bearer {token}"}


async def create_ticket(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    resp = await client.post("/api/v1/chat/stream", json={"message": TICKET_MSG}, headers=headers)
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    thread_id = next(e[1]["thread_id"] for e in events if e[0] == "thread")
    ticket_id = next(e[1]["ticket_id"] for e in events if e[0] == "approval_required")
    return str(thread_id), str(ticket_id)


def approve(
    client: AsyncClient,
    thread_id: str,
    headers: dict[str, str],
    decision: str = "approve",
    reason: str | None = None,
) -> Any:
    return client.post(
        f"/api/v1/chat/{thread_id}/approve",
        json={"decision": decision, "reason": reason},
        headers=headers,
    )


def checkpoint_state(engine: Engine, thread_id: str) -> tuple[int, str | None]:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT count(*), max(checkpoint_id) FROM checkpoints WHERE thread_id = :t"),
            {"t": thread_id},
        ).one()
    return int(row[0]), row[1]


def ticket_rows(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT status, created_by, reviewed_by, reviewed_at, decision_reason "
                    "FROM compliance_tickets ORDER BY created_at"
                )
            )
        )


def pending_ticket_id(engine: Engine, thread_id: str) -> Any:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT pending_ticket_id FROM chat_threads WHERE thread_id = :t"),
            {"t": thread_id},
        ).scalar_one()


async def test_approve_happy_path(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings, test_app: Any
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, ticket_id = await create_ticket(client, alice)
    assert pending_ticket_id(sync_engine, thread_id) is not None

    resp = await approve(client, thread_id, bob)
    assert resp.status_code == 200
    body = resp.json()
    assert body["idempotent_replay"] is False
    assert body["thread_id"] == thread_id
    assert body["ticket"]["ticket_id"] == ticket_id
    assert body["ticket"]["status"] == "approved"
    assert body["ticket"]["created_by"] == "alice"
    assert body["ticket"]["reviewed_by"] == "bob"
    assert body["ticket"]["reviewed_at"] is not None
    assert body["message"] == f"Ticket {body['ticket']['ticket_ref']} created."

    rows = ticket_rows(sync_engine)
    assert len(rows) == 1
    assert rows[0].status == "approved"
    assert rows[0].reviewed_by == "bob"
    assert rows[0].reviewed_at is not None
    assert pending_ticket_id(sync_engine, thread_id) is None
    # Lock key cleaned up
    assert await test_app.state.redis.exists(f"lock:approve:{thread_id}") == 0

    get_resp = await client.get(f"/api/v1/chat/{thread_id}", headers=alice)
    assert get_resp.json()["status"] == "idle"


async def test_reject_with_reason(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, _ = await create_ticket(client, alice)

    resp = await approve(client, thread_id, bob, "reject", "Duplicate of an existing ticket")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ticket"]["status"] == "rejected"
    assert body["ticket"]["decision_reason"] == "Duplicate of an existing ticket"
    assert body["ticket"]["reviewed_by"] == "bob"
    rows = ticket_rows(sync_engine)
    assert rows[0].status == "rejected"
    assert rows[0].decision_reason == "Duplicate of an existing ticket"
    assert pending_ticket_id(sync_engine, thread_id) is None


async def test_repeat_approve_is_idempotent_and_does_not_resume(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, _ = await create_ticket(client, alice)

    first = await approve(client, thread_id, bob)
    assert first.status_code == 200
    before = checkpoint_state(sync_engine, thread_id)

    second = await approve(client, thread_id, bob)
    assert second.status_code == 200
    body = second.json()
    assert body["idempotent_replay"] is True
    assert body["ticket"]["status"] == "approved"
    assert body["ticket"]["ticket_id"] == first.json()["ticket"]["ticket_id"]
    assert len(ticket_rows(sync_engine)) == 1
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_approve_then_reject_conflicts(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, _ = await create_ticket(client, alice)
    assert (await approve(client, thread_id, bob)).status_code == 200
    before = checkpoint_state(sync_engine, thread_id)

    resp = await approve(client, thread_id, bob, "reject", "changed my mind")
    assert resp.status_code == 409
    assert ticket_rows(sync_engine)[0].status == "approved"
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_cross_tenant_approve_is_404(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    mallory = auth(lg_settings, "mallory", "globex_inc", ["legal"])
    thread_id, _ = await create_ticket(client, alice)
    before = checkpoint_state(sync_engine, thread_id)

    resp = await approve(client, thread_id, mallory)
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    get_resp = await client.get(f"/api/v1/chat/{thread_id}", headers=mallory)
    assert get_resp.status_code == 404

    rows = ticket_rows(sync_engine)
    assert len(rows) == 1
    assert rows[0].status == "pending_approval"
    assert pending_ticket_id(sync_engine, thread_id) is not None
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_non_approver_is_403(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    carol = auth(lg_settings, "carol", "acme_corp", ["employee"])
    thread_id, _ = await create_ticket(client, alice)
    before = checkpoint_state(sync_engine, thread_id)

    resp = await approve(client, thread_id, carol)
    assert resp.status_code == 403
    assert ticket_rows(sync_engine)[0].status == "pending_approval"
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_self_approval_is_403(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    assert lg_settings.ALLOW_SELF_APPROVAL is False
    alice = auth(lg_settings, "alice", "acme_corp", ["employee", "legal"])
    thread_id, _ = await create_ticket(client, alice)
    before = checkpoint_state(sync_engine, thread_id)

    resp = await approve(client, thread_id, alice)
    assert resp.status_code == 403
    assert ticket_rows(sync_engine)[0].status == "pending_approval"
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_concurrent_approve_finalizes_once(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings, test_app: Any
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, _ = await create_ticket(client, alice)

    responses: list[Response] = await asyncio.gather(
        *[approve(client, thread_id, bob) for _ in range(5)]
    )
    finalizers = [
        r for r in responses if r.status_code == 200 and not r.json()["idempotent_replay"]
    ]
    assert len(finalizers) == 1
    for r in responses:
        if r in finalizers:
            continue
        if r.status_code == 200:
            assert r.json()["idempotent_replay"] is True
        else:
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "approval_in_progress"

    rows = ticket_rows(sync_engine)
    assert len(rows) == 1
    assert rows[0].status == "approved"
    assert rows[0].reviewed_by == "bob"
    assert await test_app.state.redis.exists(f"lock:approve:{thread_id}") == 0


async def test_approve_without_interrupt_is_409(client: AsyncClient, lg_settings: Settings) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    resp = await client.post(
        "/api/v1/chat/stream", json={"message": "What is the annual leave policy?"}, headers=alice
    )
    events = parse_sse_events(resp.text)
    assert "approval_required" not in [e[0] for e in events]
    thread_id = next(e[1]["thread_id"] for e in events if e[0] == "thread")

    resp = await approve(client, str(thread_id), bob)
    assert resp.status_code == 409


async def test_unknown_thread_is_404(client: AsyncClient, lg_settings: Settings) -> None:
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    resp = await approve(client, str(uuid.uuid4()), bob)
    assert resp.status_code == 404


async def test_tampered_thread_tenant_is_404(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    mallory = auth(lg_settings, "mallory", "globex_inc", ["legal"])
    thread_id, _ = await create_ticket(client, alice)
    with sync_engine.begin() as conn:
        conn.execute(
            text("UPDATE chat_threads SET tenant_id = 'globex_inc' WHERE thread_id = :t"),
            {"t": thread_id},
        )
    before = checkpoint_state(sync_engine, thread_id)

    resp = await approve(client, thread_id, mallory)
    assert resp.status_code == 404
    assert ticket_rows(sync_engine)[0].status == "pending_approval"
    assert checkpoint_state(sync_engine, thread_id) == before


async def test_review_audit_constraint_holds_for_all_rows(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    t1, _ = await create_ticket(client, alice)
    t2, _ = await create_ticket(client, alice)
    await create_ticket(client, alice)  # stays pending
    assert (await approve(client, t1, bob)).status_code == 200
    assert (await approve(client, t2, bob, "reject", "no")).status_code == 200

    with sync_engine.connect() as conn:
        validated = conn.execute(
            text("SELECT convalidated FROM pg_constraint WHERE conname = 'ck_ticket_review_audit'")
        ).scalar_one()
        violations = conn.execute(
            text(
                "SELECT count(*) FROM compliance_tickets WHERE NOT ("
                "(status = 'pending_approval' AND reviewed_by IS NULL AND reviewed_at IS NULL) "
                "OR (status <> 'pending_approval' AND reviewed_by IS NOT NULL "
                "AND reviewed_at IS NOT NULL))"
            )
        ).scalar_one()
    assert validated is True
    assert violations == 0
    assert sorted(r.status for r in ticket_rows(sync_engine)) == [
        "approved",
        "pending_approval",
        "rejected",
    ]


async def test_redis_unavailable_still_approves(
    client: AsyncClient, sync_engine: Engine, lg_settings: Settings, test_app: Any
) -> None:
    alice = auth(lg_settings, "alice", "acme_corp", ["employee"])
    bob = auth(lg_settings, "bob", "acme_corp", ["legal"])
    thread_id, _ = await create_ticket(client, alice)

    dead = get_async_redis(
        lg_settings.model_copy(update={"REDIS_CACHE_URL": "redis://127.0.0.1:1/1"})
    )
    live = test_app.state.redis
    test_app.state.redis = dead
    try:
        resp = await approve(client, thread_id, bob)
    finally:
        test_app.state.redis = live
        await dead.aclose()
    assert resp.status_code == 200
    assert resp.json()["idempotent_replay"] is False
    assert ticket_rows(sync_engine)[0].status == "approved"
    assert pending_ticket_id(sync_engine, thread_id) is None
