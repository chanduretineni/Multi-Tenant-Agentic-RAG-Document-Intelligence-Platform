from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.agent.graph import AgentDeps, build_graph
from app.cache.redis_client import get_async_redis
from app.config import Settings, get_settings
from app.core.context import auth_ctx
from app.ingestion.pipeline import process_job
from app.main import create_app
from app.providers.embeddings.mock import MockEmbedder
from app.providers.llm.mock import MockLLM
from app.providers.rerank.mock import MockReranker
from app.worker.resources import WorkerResources
from scripts import seed_demo
from tests.integration.retrieval_helpers import make_service

pytestmark = pytest.mark.integration

SEND_TASK = "app.worker.celery_app.celery_app.send_task"


@pytest.fixture(autouse=True)
def _reset_auth_ctx() -> Any:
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
async def client(
    async_engine: AsyncEngine, checkpointer: Any, lg_settings: Settings
) -> AsyncIterator[AsyncClient]:
    llm = MockLLM(ttft_ms=20, token_delay_ms=1)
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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await redis_client.aclose()


def _inline_ingest(
    sync_engine: Engine, worker_env: WorkerResources, errors: list[BaseException]
) -> Callable[..., SimpleNamespace]:
    """`send_task` replacement: claim the job and run the pipeline in-process (no Celery)."""

    def send_task(name: str, args: list[str], **kwargs: Any) -> SimpleNamespace:
        job_id = uuid.UUID(args[0])
        try:
            with sync_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE ingestion_jobs SET status = 'PROCESSING', attempts = 1, "
                        "started_at = now(), heartbeat_at = now() WHERE id = :id"
                    ),
                    {"id": job_id},
                )
            process_job(worker_env.session_factory, worker_env.storage, worker_env.embedder, job_id)
        except BaseException as exc:  # surfaced by the test instead of a silent poll timeout
            errors.append(exc)
            raise
        return SimpleNamespace(id="inline")

    return send_task


def test_provision_is_idempotent_and_reset_revokes(
    sync_engine: Engine, worker_env: WorkerResources, tmp_path: Path
) -> None:
    keys_file = tmp_path / "keys.json"
    first = seed_demo.provision_users(worker_env.session_factory, keys_file)
    assert set(first) == {"alice", "bob", "carol", "dave", "erin", "frank"}
    assert first["carol"].tenant_id == "acme_corp" and first["carol"].roles == ("hr_admin",)
    assert first["frank"].tenant_id == "globex_inc" and first["frank"].roles == ("hr_admin",)

    again = seed_demo.provision_users(worker_env.session_factory, keys_file)
    assert {n: u.api_key for n, u in again.items()} == {n: u.api_key for n, u in first.items()}

    reset = seed_demo.provision_users(worker_env.session_factory, keys_file, reset=True)
    assert all(reset[n].api_key != first[n].api_key for n in first)
    with sync_engine.connect() as conn:
        active = conn.execute(
            text("SELECT count(*) FROM api_keys WHERE revoked_at IS NULL")
        ).scalar_one()
        revoked = conn.execute(
            text("SELECT count(*) FROM api_keys WHERE revoked_at IS NOT NULL")
        ).scalar_one()
        tenants = conn.execute(text("SELECT count(*) FROM tenants")).scalar_one()
    assert (active, revoked, tenants) == (6, 6, 2)


async def test_walkthrough_steps_pass_in_process(
    client: AsyncClient, sync_engine: Engine, worker_env: WorkerResources, tmp_path: Path
) -> None:
    users = seed_demo.provision_users(worker_env.session_factory, tmp_path / "keys.json")
    ctx = seed_demo.DemoContext(
        client=client,
        users=users,
        session_factory=worker_env.session_factory,
        mode="mock",
        fast=True,
        poll_timeout_s=10.0,
        poll_interval_s=0.05,
    )
    errors: list[BaseException] = []
    names = [*seed_demo.DEFAULT_STEPS, "ingest-new-doc"]
    with patch(SEND_TASK, side_effect=_inline_ingest(sync_engine, worker_env, errors)):
        results = await seed_demo.run_steps(ctx, names)

    assert errors == []
    assert {r.name: r.detail for r in results if not r.passed} == {}
    assert [r.name for r in results] == names

    with sync_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar_one() == 11
        assert (
            conn.execute(
                text("SELECT count(*) FROM ingestion_jobs WHERE status <> 'COMPLETED'")
            ).scalar_one()
            == 0
        )
        assert conn.execute(text("SELECT count(*) FROM compliance_tickets")).scalar_one() == 1

    seed_demo.cleanup(ctx)
    with sync_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM compliance_tickets")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM chat_threads")).scalar_one() == 0
