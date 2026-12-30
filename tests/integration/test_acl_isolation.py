from __future__ import annotations

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.auth.jwt_auth import issue_jwt
from app.config import get_settings
from app.core.context import AuthContext, auth_ctx, set_auth_context
from app.core.errors import Unauthenticated
from app.main import create_app
from app.providers.rerank.mock import MockReranker
from app.retrieval.query_text import build_or_tsquery
from app.retrieval.repository import ChunkRepository
from app.retrieval.schemas import RetrievalMode
from app.retrieval.sql import HYBRID_SQL, VECTOR_ONLY_SQL
from tests.integration.retrieval_helpers import (
    allowed_chunk_ids,
    insert_doc,
    make_service,
    mock_embedder,
    text_vec,
)

pytestmark = pytest.mark.integration

HANDBOOK = [
    "passwords must be rotated every 90 days",
    "service account secrets must be rotated every 180 days",
    "remote access requires multi factor authentication",
    "expense receipts above 75 dollars must be attached",
    "laptops must use full disk encryption",
]
SALARY = [
    "salary bands for senior engineers",
    "disciplinary steps and written warnings",
    "passwords must be rotated every 90 days",  # same text as a handbook chunk, different ACL
]
QUERIES = [*HANDBOOK, *SALARY, "salary band", "POL-SEC-014 password rotation", "vacation policy"]
MODES = list(RetrievalMode)

CALLERS: list[tuple[str, frozenset[str]]] = [
    ("acme_corp", frozenset({"employee"})),
    ("acme_corp", frozenset({"hr_admin"})),
    ("acme_corp", frozenset({"employee", "legal"})),
    ("globex_inc", frozenset({"employee"})),
    ("globex_inc", frozenset({"legal", "hr_admin"})),
    ("acme_corp", frozenset({"intern"})),  # no document grants this role
]


@pytest.fixture
def corpus(sync_engine: Engine) -> None:
    for tenant in ("acme_corp", "globex_inc"):
        short = tenant.split("_")[0]
        insert_doc(
            sync_engine,
            tenant=tenant,
            slug=f"{short}-handbook",
            roles=["employee", "legal"],
            chunks=[(t, text_vec(t)) for t in HANDBOOK],
        )
        insert_doc(
            sync_engine,
            tenant=tenant,
            slug=f"{short}-compensation",
            roles=["hr_admin"],
            chunks=[(t, text_vec(t)) for t in SALARY],
        )


def _ctx(tenant: str, roles: frozenset[str]) -> AuthContext:
    return AuthContext(sub="tester", tenant_id=tenant, roles=roles)


async def test_no_hit_ever_crosses_tenant_or_role_boundary(
    corpus: None, sync_engine: Engine, async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    total_hits = 0
    for tenant, roles in CALLERS:
        allowed = allowed_chunk_ids(sync_engine, tenant, sorted(roles))
        set_auth_context(_ctx(tenant, roles))
        for mode in MODES:
            for query in QUERIES:
                result = await service.search(query, mode, top_k=10, use_cache=False)
                ids = {h.chunk_id for h in result.hits}
                assert ids <= allowed, (tenant, sorted(roles), mode, query)
                total_hits += len(result.hits)
                for hit in result.hits:
                    assert hit.doc_slug.startswith(tenant.split("_")[0] + "-")
                    if "hr_admin" not in roles:
                        assert "compensation" not in hit.doc_slug
    assert total_hits > 100  # the assertions above were not vacuous


async def test_role_without_any_grant_gets_nothing(corpus: None, async_engine: AsyncEngine) -> None:
    service = make_service(async_engine)
    set_auth_context(_ctx("acme_corp", frozenset({"intern"})))
    for mode in MODES:
        result = await service.search(HANDBOOK[0], mode, top_k=10, use_cache=False)
        assert result.hits == []


async def test_hr_only_document_invisible_to_employee_but_visible_to_hr(
    corpus: None, async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    set_auth_context(_ctx("acme_corp", frozenset({"employee"})))
    for mode in MODES:
        result = await service.search("salary bands for senior engineers", mode, 10, False)
        assert result.hits  # employee still gets handbook chunks
        assert all(h.doc_slug == "acme-handbook" for h in result.hits)

    set_auth_context(_ctx("acme_corp", frozenset({"hr_admin"})))
    hr = await service.search("salary bands for senior engineers", RetrievalMode.hybrid, 5, False)
    assert hr.hits[0].doc_slug == "acme-compensation"


async def test_identical_text_in_two_tenants_never_mixes(
    corpus: None, async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    seen: dict[str, set[str]] = {}
    # Run A then B then A in the same process/service: the ContextVar switch must not leak.
    for tenant in ("acme_corp", "globex_inc", "acme_corp"):
        set_auth_context(_ctx(tenant, frozenset({"employee"})))
        for mode in MODES:
            result = await service.search(HANDBOOK[0], mode, top_k=10, use_cache=False)
            assert {h.doc_slug for h in result.hits} == {f"{tenant.split('_')[0]}-handbook"}
            seen.setdefault(tenant, set()).update(h.chunk_id for h in result.hits)
    assert seen["acme_corp"].isdisjoint(seen["globex_inc"])


async def test_repository_without_auth_context_raises_unauthenticated(
    corpus: None, async_engine: AsyncEngine
) -> None:
    auth_ctx.set(None)
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    qvec = mock_embedder().embed_query("x")
    async with sm() as session:
        repo = ChunkRepository(session)
        for sql in (HYBRID_SQL, VECTOR_ONLY_SQL):
            with pytest.raises(Unauthenticated):
                await repo.search(sql, qvec, build_or_tsquery("x"), 10, 5)


async def test_repository_rejects_non_allowlisted_sql(async_engine: AsyncEngine) -> None:
    set_auth_context(_ctx("acme_corp", frozenset({"employee"})))
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    async with sm() as session:
        with pytest.raises(ValueError, match="mode_sql"):
            await ChunkRepository(session).search("SELECT 1", [0.0], "", 10, 5)


async def _scan_settings(session: AsyncSession) -> tuple[str, str, str]:
    row = (
        await session.execute(
            text(
                "SELECT current_setting('hnsw.iterative_scan'), "
                "current_setting('hnsw.ef_search'), current_setting('hnsw.max_scan_tuples')"
            )
        )
    ).one()
    return (row[0], row[1], row[2])


async def test_repository_applies_hnsw_settings_transaction_locally(
    corpus: None, async_engine: AsyncEngine
) -> None:
    set_auth_context(_ctx("acme_corp", frozenset({"employee"})))
    settings = get_settings()
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    async with sm() as session:
        await ChunkRepository(session).search(
            VECTOR_ONLY_SQL, mock_embedder().embed_query("x"), "", 10, 5
        )
        assert await _scan_settings(session) == (
            "relaxed_order",
            str(settings.HNSW_EF_SEARCH),
            str(settings.HNSW_MAX_SCAN_TUPLES),
        )
        await session.rollback()
        # Transaction-local: nothing leaks into the next transaction on the same connection.
        assert (await _scan_settings(session))[0] != "relaxed_order"


async def test_endpoint_is_tenant_and_role_scoped(corpus: None, async_engine: AsyncEngine) -> None:
    settings = get_settings()
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    app = create_app(session_factory=lambda: sm)
    app.state.embedder = mock_embedder()
    app.state.reranker = MockReranker()

    def token(tenant: str, roles: list[str]) -> str:
        return issue_jwt(tenant_id=tenant, sub="u", roles=roles, ttl_minutes=5, settings=settings)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://test",
    ) as client:
        no_auth = await client.post("/api/v1/retrieval/search", json={"query": "x"})
        assert no_auth.status_code == 401

        bad = await client.post(
            "/api/v1/retrieval/search",
            headers={"Authorization": f"Bearer {token('acme_corp', ['employee'])}"},
            json={"query": "x", "top_k": 0},
        )
        assert bad.status_code == 422

        for mode in ("vector_only", "hybrid", "hybrid_rerank"):
            resp = await client.post(
                "/api/v1/retrieval/search",
                headers={"Authorization": f"Bearer {token('globex_inc', ['employee'])}"},
                json={"query": "salary bands for senior engineers", "mode": mode, "top_k": 5},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["mode"] == mode and body["cache_hit"] is False
            assert set(body["timings"]) == {"embed_ms", "sql_ms", "rerank_ms", "total_ms"}
            assert body["hits"]
            assert {h["doc_slug"] for h in body["hits"]} == {"globex-handbook"}
            assert {
                "chunk_id",
                "doc_title",
                "page_start",
                "page_end",
                "section_path",
                "score",
                "rrf_score",
                "vec_rank",
                "fts_rank",
                "content",
            } <= set(body["hits"][0])
