"""Filtered HNSW search: why ``hnsw.iterative_scan`` matters for a small tenant beside a big one."""

from __future__ import annotations

import random

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config import get_settings
from app.core.context import AuthContext, set_auth_context
from app.retrieval.repository import ChunkRepository
from app.retrieval.sql import (
    SET_SCAN_CONFIG_SQL,
    VECTOR_ONLY_SQL,
    scan_config_params,
    search_params,
)
from tests.integration.retrieval_helpers import dim, ensure_tenant, insert_doc

pytestmark = pytest.mark.integration

BIG_TENANT = "big_corp"
SMALL_TENANT = "small_corp"
BIG_ROWS = 20_000
SMALL_ROWS = 50
TOP_N = 10
ROLES = ["employee"]

HNSW_INDEX_SQL = (
    "CREATE INDEX ix_chunks_embedding_hnsw ON chunks "
    "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
)


def _random_unit_vec(seed: int) -> list[float]:
    rng = random.Random(seed)  # noqa: S311 - deterministic test data
    vec = [rng.gauss(0.0, 1.0) for _ in range(dim())]
    norm = sum(x * x for x in vec) ** 0.5
    return [x / norm for x in vec]


@pytest.fixture
def two_tenants(sync_engine: Engine) -> None:
    """20k chunks for one tenant and 50 for another; HNSW is built after the bulk load."""
    with sync_engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw"))

    big_doc = insert_doc(sync_engine, tenant=BIG_TENANT, slug="big-doc", roles=ROLES, chunks=[])
    insert_doc(
        sync_engine,
        tenant=SMALL_TENANT,
        slug="small-doc",
        roles=ROLES,
        chunks=[(f"small chunk {i}", _random_unit_vec(i)) for i in range(SMALL_ROWS)],
    )
    ensure_tenant(sync_engine, BIG_TENANT)
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, "
                "page_start, page_end, section_path, content, token_estimate, embedding, "
                "embedding_model) "
                "SELECT :t, :d, CAST(:roles AS text[]), g, 1, 1, '', 'big chunk ' || g, 5, "
                "(SELECT array_agg(random()::real) FROM generate_series(1, :dim) WHERE g > 0)"
                "::vector, 'mock' FROM generate_series(1, :n) AS g"
            ),
            {"t": BIG_TENANT, "d": big_doc, "roles": ROLES, "dim": dim(), "n": BIG_ROWS},
        )
    with sync_engine.begin() as conn:
        conn.execute(text(HNSW_INDEX_SQL))
    with sync_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE chunks"))


def _query_vec() -> list[float]:
    return _random_unit_vec(10_001)


def _forced_hnsw_hits(sync_engine: Engine, iterative_scan: str) -> tuple[int, str]:
    """Run VECTOR_ONLY_SQL for the small tenant with the HNSW index forced; roll back afterwards."""
    settings = get_settings()
    params = search_params(
        tenant_id=SMALL_TENANT,
        roles=ROLES,
        qvec=_query_vec(),
        tsq="",
        cand_k=TOP_N,
        top_n=TOP_N,
        rrf_k=settings.RRF_K,
    )
    del params["tsq"]
    with sync_engine.connect() as conn:
        trans = conn.begin()
        try:
            # Make the planner choose the HNSW index (the tenant btree and seqscan would hide
            # the effect); everything here is undone by the rollback below.
            conn.execute(text("DROP INDEX ix_chunks_tenant"))
            conn.execute(text("SET LOCAL enable_seqscan = off"))
            conn.execute(
                text(SET_SCAN_CONFIG_SQL),
                scan_config_params(settings.HNSW_EF_SEARCH, settings.HNSW_MAX_SCAN_TUPLES),
            )
            conn.execute(
                text("SELECT set_config('hnsw.iterative_scan', :v, true)"), {"v": iterative_scan}
            )
            plan = "\n".join(
                row[0] for row in conn.execute(text("EXPLAIN " + VECTOR_ONLY_SQL), params)
            )
            rows = conn.execute(text(VECTOR_ONLY_SQL), params).all()
            return len(rows), plan
        finally:
            trans.rollback()


def test_iterative_scan_is_what_makes_small_tenant_search_complete(
    two_tenants: None, sync_engine: Engine
) -> None:
    off_count, off_plan = _forced_hnsw_hits(sync_engine, "off")
    relaxed_count, relaxed_plan = _forced_hnsw_hits(sync_engine, "relaxed_order")

    assert "ix_chunks_embedding_hnsw" in off_plan
    assert "ix_chunks_embedding_hnsw" in relaxed_plan
    assert relaxed_count == TOP_N
    assert off_count < TOP_N  # the HNSW result list is filled with the big tenant's rows

    # The forced-plan transaction was rolled back: the tenant index is back.
    with sync_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_chunks_tenant'")
            ).scalar_one()
            == 1
        )


async def test_repository_returns_full_top_n_for_small_tenant(
    two_tenants: None, async_engine: AsyncEngine
) -> None:
    set_auth_context(AuthContext(sub="tester", tenant_id=SMALL_TENANT, roles=frozenset(ROLES)))
    sm = async_sessionmaker(async_engine, expire_on_commit=False)
    async with sm() as session:
        hits = await ChunkRepository(session).search(
            VECTOR_ONLY_SQL, _query_vec(), "", cand_k=TOP_N * 5, top_n=TOP_N
        )
    assert len(hits) == TOP_N
    assert all(h.doc_slug == "small-doc" for h in hits)
    assert [h.vec_rank for h in hits] == list(range(1, TOP_N + 1))
