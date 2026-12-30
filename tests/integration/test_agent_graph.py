from __future__ import annotations

import logging
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from langgraph.checkpoint.serde import _msgpack
from langgraph.types import Command
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.config import Settings, get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import Forbidden
from app.providers.llm.mock import MockLLM
from tests.integration.retrieval_helpers import insert_doc, make_service, text_vec

pytestmark = pytest.mark.integration

LEAVE = "Leave policy: employees receive 25 days of annual leave."
TICKET_Q = "Please create a compliance ticket for the missing data retention policy"


def assert_json_native(value: Any, path: str = "state") -> None:
    if value is None or isinstance(value, (str, int, float, bool)):
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            assert_json_native(item, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str), f"{path} has non-str key {key!r}"
            assert_json_native(item, f"{path}.{key}")
        return
    raise AssertionError(f"{path} is {type(value).__name__}, not JSON-native")


def _as(sub: str, *roles: str, tenant: str = "acme_corp") -> None:
    set_auth_context(AuthContext(sub=sub, tenant_id=tenant, roles=frozenset(roles)))


def _input(thread: uuid.UUID, question: str, tenant: str = "acme_corp") -> dict[str, Any]:
    return {
        "tenant_id": tenant,
        "sub": "alice",
        "thread_id": str(thread),
        "request_id": uuid.uuid4().hex,
        "question": question,
    }


def _cfg(thread: uuid.UUID) -> dict[str, Any]:
    return {"configurable": {"thread_id": str(thread)}}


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
def thread(sync_engine: Engine) -> uuid.UUID:
    thread_id = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO chat_threads (thread_id, tenant_id, created_by) "
                "VALUES (:t, 'acme_corp', 'alice')"
            ),
            {"t": thread_id},
        )
    return thread_id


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
    return MockLLM(ttft_ms=0, token_delay_ms=0)


def _deps(async_engine: AsyncEngine, llm: MockLLM, settings: Settings) -> AgentDeps:
    return AgentDeps(
        llm=llm,
        retrieval=make_service(async_engine),
        session_factory=async_sessionmaker(async_engine, expire_on_commit=False),
        settings=settings,
    )


@pytest.fixture
def graph(async_engine: AsyncEngine, checkpointer: Any, llm: MockLLM, lg_settings: Settings) -> Any:
    return build_graph(checkpointer, _deps(async_engine, llm, lg_settings))


def _ticket_rows(engine: Engine) -> list[Any]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text("SELECT status, reviewed_by, decision_reason FROM compliance_tickets")
            ).all()
        )


async def test_qa_path_cited_answer_events_and_strict_msgpack(
    graph: Any, thread: uuid.UUID, llm: MockLLM, caplog: pytest.LogCaptureFixture
) -> None:
    assert os.environ["LANGGRAPH_STRICT_MSGPACK"] == "true"
    assert _msgpack.STRICT_MSGPACK_ENABLED
    _as("alice", "employee")
    caplog.set_level(logging.WARNING)

    events = [
        e
        async for e in graph.astream(
            _input(thread, "What is the leave policy?"), _cfg(thread), stream_mode="custom"
        )
    ]
    names = [e["event"] for e in events]
    assert names[0] == "node_start" and "retrieval" in names and "token" in names
    assert names.index("retrieval") < names.index("token") < names.index("citations")
    assert [e["node"] for e in events if e["event"] == "node_end"] == [
        "route_query",
        "execute_tools",
        "synthesize_and_validate",
    ]

    state = await graph.aget_state(_cfg(thread))  # reads the checkpoint through the strict serde
    values = state.values
    assert values["route_source"] == "llm" and values["intent"] == "document_qa"
    assert values["retrieved"] and values["answer"]["refused"] is False
    assert values["answer"]["citations"] == [{"doc": "handbook", "page": 1}]
    assert values["answer_changed"] is False
    assert "roles" not in values
    assert_json_native(values)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert llm.stream_calls == 1


async def test_low_score_gate_refuses_without_llm(
    async_engine: AsyncEngine,
    checkpointer: Any,
    llm: MockLLM,
    lg_settings: Settings,
    thread: uuid.UUID,
) -> None:
    settings = lg_settings.model_copy(update={"REFUSAL_MIN_RERANK_SCORE": 1e9})
    graph = build_graph(checkpointer, _deps(async_engine, llm, settings))
    _as("alice", "employee")
    out = await graph.ainvoke(_input(thread, "What is the leave policy?"), _cfg(thread))
    assert out["answer"]["refused"] is True
    assert out["answer"]["refusal_reason"] == "insufficient_evidence"
    assert llm.stream_calls == 0 and llm.json_calls == 1  # only the routing call


async def test_no_visible_documents_refuses(graph: Any, thread: uuid.UUID, llm: MockLLM) -> None:
    _as("alice", "contractor")  # role cannot see the seeded document
    out = await graph.ainvoke(_input(thread, "What is the leave policy?"), _cfg(thread))
    assert out["answer"]["refusal_reason"] == "insufficient_evidence"
    assert out["retrieved"] == [] and llm.stream_calls == 0


async def test_metadata_path_uses_no_llm(graph: Any, thread: uuid.UUID, llm: MockLLM) -> None:
    _as("alice", "employee")
    out = await graph.ainvoke(_input(thread, "How many documents do we have?"), _cfg(thread))
    assert out["route_source"] == "rules" and out["metric"] == "document_count"
    assert out["answer"]["answer"] == "You can access 1 document."
    assert out["answer"]["refused"] is False and out["answer"]["citations"] == []
    assert llm.calls == 0


async def test_out_of_scope_refuses_without_llm(
    graph: Any, thread: uuid.UUID, llm: MockLLM
) -> None:
    _as("alice", "employee")
    out = await graph.ainvoke(_input(thread, "Tell me a joke"), _cfg(thread))
    assert out["answer"]["refusal_reason"] == "out_of_scope"
    assert llm.calls == 0


async def test_foreign_tenant_context_is_forbidden(graph: Any, thread: uuid.UUID) -> None:
    _as("mallory", "employee", tenant="globex_inc")
    with pytest.raises(Forbidden):
        await graph.ainvoke(_input(thread, "What is the leave policy?"), _cfg(thread))


async def test_approval_interrupt_then_approve(
    graph: Any,
    thread: uuid.UUID,
    llm: MockLLM,
    sync_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    _as("alice", "employee")
    out = await graph.ainvoke(_input(thread, TICKET_Q), _cfg(thread))
    (interrupt,) = out["__interrupt__"]
    payload = interrupt.value
    assert payload["type"] == "approval_required"
    assert payload["action"] == "create_compliance_ticket"
    assert payload["args"]["severity"] == "medium"
    assert _ticket_rows(sync_engine) == [("pending_approval", None, None)]

    snapshot = await graph.aget_state(_cfg(thread))
    assert snapshot.next == ("await_approval",)
    assert_json_native(snapshot.values)
    assert snapshot.values["ticket_ref"] == payload["ticket_ref"]

    _as("bob", "hr_admin")
    calls_before = llm.calls
    resumed = await graph.ainvoke(
        Command(resume={"decision": "approve", "reason": None, "reviewed_by": "mallory"}),
        _cfg(thread),
    )
    assert resumed["answer"]["answer"] == f"Ticket {payload['ticket_ref']} created."
    assert llm.calls == calls_before  # no LLM after approval
    assert _ticket_rows(sync_engine) == [("approved", "bob", None)]  # identity from auth only
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    final = await graph.aget_state(_cfg(thread))
    assert final.next == () and final.values["ticket_status"] == "approved"
    assert_json_native(final.values)


async def test_restart_resumes_on_new_graph_instance_once(
    graph: Any,
    async_engine: AsyncEngine,
    lg_settings: Settings,
    thread: uuid.UUID,
    sync_engine: Engine,
) -> None:
    _as("alice", "employee")
    await graph.ainvoke(_input(thread, TICKET_Q), _cfg(thread))

    # "Restart": a brand-new pool, saver, graph and LLM over the same database.
    async with open_checkpointer(lg_settings) as saver2:
        graph2 = build_graph(saver2, _deps(async_engine, MockLLM(0, 0), lg_settings))
        _as("bob", "hr_admin")
        out = await graph2.ainvoke(Command(resume={"decision": "approve"}), _cfg(thread))
        assert out["ticket_status"] == "approved"
    assert _ticket_rows(sync_engine) == [("approved", "bob", None)]


async def test_reject_stores_reason(graph: Any, thread: uuid.UUID, sync_engine: Engine) -> None:
    _as("alice", "employee")
    out = await graph.ainvoke(_input(thread, TICKET_Q), _cfg(thread))
    ref = out["__interrupt__"][0].value["ticket_ref"]

    _as("bob", "hr_admin")
    done = await graph.ainvoke(
        Command(resume={"decision": "reject", "reason": "policy already exists"}), _cfg(thread)
    )
    assert done["answer"]["answer"] == f"Ticket {ref} rejected: policy already exists"
    assert _ticket_rows(sync_engine) == [("rejected", "bob", "policy already exists")]


async def test_reasking_after_decision_is_idempotent(
    graph: Any, thread: uuid.UUID, sync_engine: Engine
) -> None:
    _as("alice", "employee")
    first = await graph.ainvoke(_input(thread, TICKET_Q), _cfg(thread))
    ref = first["__interrupt__"][0].value["ticket_ref"]
    _as("bob", "hr_admin")
    await graph.ainvoke(Command(resume={"decision": "approve"}), _cfg(thread))

    _as("alice", "employee")
    again = await graph.ainvoke(_input(thread, TICKET_Q), _cfg(thread))
    assert "__interrupt__" not in again
    assert again["answer"]["answer"] == f"Ticket {ref} was already approved."
    assert len(_ticket_rows(sync_engine)) == 1
