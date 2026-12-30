"""Phase-2 end-to-end journeys through the ASGI app (lifespan on) with real models.

Real ``LocalSentenceTransformerEmbedder`` + ``CrossEncoderReranker`` + ``MockLLM``; uploaded demo
PDFs are ingested inline (no Celery). Tenants are unique per test so shared Redis/MinIO state is
removable.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import sessionmaker

from app.agent.checkpointer import open_checkpointer
from app.auth.jwt_auth import issue_jwt
from app.cache.redis_client import get_sync_redis
from app.config import Settings, get_settings
from app.core.context import auth_ctx
from app.main import create_app
from app.providers.embeddings.local_st import LocalSentenceTransformerEmbedder
from app.providers.llm.mock import MockLLM
from app.providers.rerank.cross_encoder import CrossEncoderReranker
from app.retrieval.schemas import RetrievalMode
from app.storage.s3 import get_s3_storage
from app.worker.resources import WorkerResources
from scripts import seed_demo
from tests.integration.retrieval_helpers import ensure_tenant
from tests.integration.test_seed_demo import SEND_TASK, _inline_ingest
from tests.integration.test_sse_stream import parse_sse_events

pytestmark = pytest.mark.slow  # loads real models; excluded from `-m "integration and not slow"`

ACME_SEC = "acme-information-security-policy"
ACME_COMP = "acme-compensation-and-disciplinary-policy"
GLOBEX_SEC = "globex-information-security-policy"
SUBSET = (ACME_SEC, ACME_COMP, GLOBEX_SEC)
MODES = [m.value for m in RetrievalMode]
QUERY = "POL-SEC-014 password rotation"
RAG_QUESTION = "What is the password rotation interval required by POL-SEC-014?"
TICKET_MESSAGE = "Please open a compliance ticket: contractors have no password policy documented"


@dataclass
class Stack:
    client: AsyncClient
    app: Any
    settings: Settings
    acme: str
    globex: str
    worker_errors: list[BaseException] = field(default_factory=list)

    def headers(self, tenant: str, sub: str, role: str) -> dict[str, str]:
        token = issue_jwt(
            sub=sub, tenant_id=tenant, roles=[role], ttl_minutes=30, settings=self.settings
        )
        return {"Authorization": f"Bearer {token}"}

    @property
    def alice(self) -> dict[str, str]:
        return self.headers(self.acme, "alice", "employee")

    @property
    def bob(self) -> dict[str, str]:
        return self.headers(self.acme, "bob", "legal")

    @property
    def carol(self) -> dict[str, str]:
        return self.headers(self.acme, "carol", "hr_admin")

    @property
    def dave(self) -> dict[str, str]:
        return self.headers(self.globex, "dave", "employee")

    @property
    def erin(self) -> dict[str, str]:
        return self.headers(self.globex, "erin", "legal")

    def uploader(self, slug: str) -> dict[str, str]:
        if slug.startswith("globex-"):
            return self.headers(self.globex, "frank", "hr_admin")
        return self.carol


@pytest.fixture(scope="module")
def real_embedder() -> LocalSentenceTransformerEmbedder:
    s = get_settings()
    return LocalSentenceTransformerEmbedder(
        model_name=s.EMBEDDING_MODEL,
        dim=s.EMBEDDING_DIM,
        query_prefix=s.EMBEDDING_QUERY_PREFIX,
        batch_size=s.EMBED_BATCH_SIZE,
    )


@pytest.fixture(scope="module")
def real_reranker() -> CrossEncoderReranker:
    return CrossEncoderReranker(model_name=get_settings().RERANKER_MODEL)


@pytest.fixture
def lg_settings(test_db_urls: tuple[str, str]) -> Settings:
    url = test_db_urls[1].replace("postgresql+asyncpg", "postgresql", 1)
    return get_settings().model_copy(update={"LANGGRAPH_DATABASE_URL": url})


@pytest.fixture
async def stack(
    monkeypatch: pytest.MonkeyPatch,
    async_engine: AsyncEngine,
    sync_engine: Engine,
    lg_settings: Settings,
    real_embedder: LocalSentenceTransformerEmbedder,
    real_reranker: CrossEncoderReranker,
) -> AsyncIterator[Stack]:
    tag = uuid.uuid4().hex[:8]
    acme, globex = f"e2e_acme_{tag}", f"e2e_globex_{tag}"
    ensure_tenant(sync_engine, acme)
    ensure_tenant(sync_engine, globex)

    monkeypatch.setattr("app.main.get_settings", lambda: lg_settings)
    monkeypatch.setattr("app.main.build_embedder", lambda _s: real_embedder)
    monkeypatch.setattr("app.main.build_reranker", lambda _s: real_reranker)
    monkeypatch.setattr("app.main.build_llm", lambda _s: MockLLM(ttft_ms=20, token_delay_ms=1))

    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sm)

    resources = WorkerResources(
        session_factory=sessionmaker(sync_engine, expire_on_commit=False),
        storage=get_s3_storage(),
        embedder=real_embedder,
    )
    errors: list[BaseException] = []
    redis_sync = get_sync_redis(lg_settings)
    try:
        async with open_checkpointer(lg_settings) as saver:
            await saver.setup()  # checkpoint tables in the throwaway DB
        with patch(SEND_TASK, side_effect=_inline_ingest(sync_engine, resources, errors)):
            async with app.router.lifespan_context(app):
                assert app.state.startup_checks_ok is True
                assert app.state.rate_limiter is not None
                assert app.state.retrieval_cache is not None
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as client:
                    yield Stack(client, app, lg_settings, acme, globex, errors)
    finally:
        auth_ctx.set(None)
        with sync_engine.connect() as conn:
            keys = list(conn.execute(text("SELECT s3_key FROM documents")).scalars())
        storage = get_s3_storage()
        for key in keys:
            storage.client.delete_object(Bucket=storage.bucket, Key=key)
        for tenant in (acme, globex):
            for pattern in (f"rag:{tenant}:*", f"rl:{tenant}*"):
                for redis_key in redis_sync.scan_iter(match=pattern):
                    redis_sync.delete(redis_key)
        redis_sync.close()


def _manifest_docs() -> dict[str, dict[str, Any]]:
    docs = {d["slug"]: d for d in seed_demo.load_manifest()["documents"]}
    return {slug: docs[slug] for slug in SUBSET}


async def _upload(stack: Stack, slug: str) -> Response:
    doc = _manifest_docs()[slug]
    data = (seed_demo.REPO_ROOT / doc["path"]).read_bytes()
    return await stack.client.post(
        "/api/v1/documents",
        files={"file": (doc["filename"], data, "application/pdf")},
        data={"allowed_roles": ",".join(doc["allowed_roles"]), "title": doc["title"]},
        headers=stack.uploader(slug),
    )


async def _wait_completed(stack: Stack, slug: str, job_id: str) -> None:
    for _ in range(100):
        resp = await stack.client.get(f"/api/v1/jobs/{job_id}", headers=stack.uploader(slug))
        assert resp.status_code == 200, resp.text
        status = resp.json()["status"]
        assert status not in ("FAILED", "DLQ"), resp.text
        if status == "COMPLETED":
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"job {job_id} for {slug} did not complete")


async def _ingest_subset(stack: Stack) -> dict[str, dict[str, Any]]:
    bodies: dict[str, dict[str, Any]] = {}
    for slug in SUBSET:
        resp = await _upload(stack, slug)
        assert resp.status_code == 202, resp.text
        bodies[slug] = resp.json()
        assert bodies[slug]["slug"] == slug
        assert bodies[slug]["duplicate"] is False
    for slug, body in bodies.items():
        await _wait_completed(stack, slug, str(body["job_id"]))
    assert stack.worker_errors == []
    return bodies


@pytest.fixture
async def ingested(stack: Stack) -> dict[str, dict[str, Any]]:
    return await _ingest_subset(stack)


async def _search(stack: Stack, headers: dict[str, str], query: str, mode: str) -> Response:
    resp = await stack.client.post(
        "/api/v1/retrieval/search",
        json={"query": query, "mode": mode, "top_k": 5},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp


async def _chat(
    stack: Stack, headers: dict[str, str], message: str
) -> list[tuple[str, dict[str, Any]]]:
    resp = await stack.client.post(
        "/api/v1/chat/stream", json={"message": message}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    return parse_sse_events(resp.text)


def _event(events: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any]:
    return next(data for ev, data in events if ev == name)


async def test_upload_wait_completed_and_duplicate(stack: Stack, sync_engine: Engine) -> None:
    bodies = await _ingest_subset(stack)

    with sync_engine.connect() as conn:
        statuses = set(conn.execute(text("SELECT status FROM ingestion_jobs")).scalars())
        chunk_tenants = set(conn.execute(text("SELECT DISTINCT tenant_id FROM chunks")).scalars())
    assert statuses == {"COMPLETED"}
    assert chunk_tenants == {stack.acme, stack.globex}

    again = await _upload(stack, ACME_SEC)
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["document_id"] == bodies[ACME_SEC]["document_id"]


async def test_search_modes_cache_and_acl(stack: Stack, ingested: dict[str, Any]) -> None:
    for mode in MODES:
        first = (await _search(stack, stack.alice, QUERY, mode)).json()
        assert first["mode"] == mode
        assert first["cache_hit"] is False
        assert first["hits"], mode
        assert {h["doc_slug"] for h in first["hits"]} == {ACME_SEC}
        timings = first["timings"]
        assert timings["total_ms"] > 0 and timings["embed_ms"] > 0 and timings["sql_ms"] > 0
        if mode == "hybrid_rerank":
            assert timings["rerank_ms"] > 0
        else:
            assert timings["rerank_ms"] == 0

        second = (await _search(stack, stack.alice, QUERY, mode)).json()
        assert second["cache_hit"] is True
        assert [h["chunk_id"] for h in second["hits"]] == [h["chunk_id"] for h in first["hits"]]

        # employee never sees the hr_admin-only compensation doc nor any Globex doc
        raw = (await _search(stack, stack.alice, "salary band", mode)).text
        assert ACME_COMP not in raw and GLOBEX_SEC not in raw

        # Globex never sees Acme
        dave = (await _search(stack, stack.dave, QUERY, mode)).json()
        assert dave["hits"]
        assert {h["doc_slug"] for h in dave["hits"]} == {GLOBEX_SEC}

    carol = (await _search(stack, stack.carol, "salary band", "hybrid_rerank")).json()
    assert ACME_COMP in {h["doc_slug"] for h in carol["hits"]}
    assert GLOBEX_SEC not in {h["doc_slug"] for h in carol["hits"]}


async def test_chat_stream_events_citation_and_ttft(stack: Stack, ingested: dict[str, Any]) -> None:
    events = await _chat(stack, stack.alice, RAG_QUESTION)
    names = [name for name, _ in events]

    assert names[0] == "thread" and names[-1] == "done"
    assert "error" not in names
    positions = [names.index(n) for n in ("node_start", "retrieval", "token", "final", "done")]
    assert positions == sorted(positions)
    seqs = [data["seq"] for _, data in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

    final = _event(events, "final")
    assert final["refused"] is False
    match = re.search(rf"\[({re.escape(ACME_SEC)}):(\d+)\]", final["answer"])
    assert match is not None, final["answer"]
    assert (ACME_SEC, match.group(2)) in {(c["doc"], str(c["page"])) for c in final["citations"]}
    metrics = final["metrics"]
    assert metrics["ttft_ms"] is not None
    assert 0 < metrics["ttft_ms"] < metrics["total_ms"]


async def test_hitl_approval_flow(stack: Stack, ingested: dict[str, Any]) -> None:
    events = await _chat(stack, stack.alice, TICKET_MESSAGE)
    names = [name for name, _ in events]
    assert "approval_required" in names and "final" not in names
    thread_id = _event(events, "thread")["thread_id"]
    approval = _event(events, "approval_required")
    assert approval["ticket_id"] and approval["ticket_ref"]

    url = f"/api/v1/chat/{thread_id}/approve"
    body = {"decision": "approve"}
    assert (await stack.client.post(url, json=body, headers=stack.erin)).status_code == 404
    assert (await stack.client.post(url, json=body, headers=stack.alice)).status_code == 403

    approved = await stack.client.post(url, json=body, headers=stack.bob)
    assert approved.status_code == 200, approved.text
    assert approved.json()["ticket"]["status"] == "approved"
    assert approved.json()["idempotent_replay"] is False

    replay = await stack.client.post(url, json=body, headers=stack.bob)
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
