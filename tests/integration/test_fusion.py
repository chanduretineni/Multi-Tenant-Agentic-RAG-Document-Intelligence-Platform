from __future__ import annotations

import math

import pytest
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.core.context import AuthContext, set_auth_context
from app.retrieval.schemas import RetrievalMode
from tests.integration.retrieval_helpers import insert_doc, make_service, mock_embedder
from tests.integration.retrieval_helpers import text_vec as _text_vec

pytestmark = pytest.mark.integration

RRF_K = get_settings().RRF_K
QUERY = "POL-SEC-014"
ID_CHUNK = "POL-SEC-014 requires password rotation every 90 days and 14 characters minimum."
DECOYS = [
    "POL-SEC-019 requires service account secret rotation every 180 days.",
    "POL-SEC-021 requires multi factor authentication for remote access.",
    "POL-SEC-022 requires full disk encryption on every laptop.",
    "POL-SEC-030 requires quarterly access reviews for privileged accounts.",
]


def _unit(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


@pytest.fixture
def crafted(sync_engine: Engine) -> list[str]:
    """Decoys sit next to the query vector; the ID-bearing chunk is the farthest vector."""
    qvec = _text_vec(QUERY)
    embedder = mock_embedder()
    chunks: list[tuple[str, list[float]]] = [(ID_CHUNK, [-x for x in qvec])]
    for i, text in enumerate(DECOYS, start=1):
        noise = embedder.embed_query(f"noise-{i}")
        chunks.append((text, _unit([q + 0.1 * i * n for q, n in zip(qvec, noise, strict=True)])))
    insert_doc(
        sync_engine,
        tenant="acme_corp",
        slug="acme-information-security-policy",
        roles=["employee"],
        chunks=chunks,
    )
    return [ID_CHUNK, *DECOYS]


def _employee() -> None:
    set_auth_context(AuthContext(sub="t", tenant_id="acme_corp", roles=frozenset({"employee"})))


async def test_exact_id_query_ranks_id_chunk_first_in_hybrid_but_not_vector_only(
    crafted: list[str], async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    _employee()

    vector = await service.search(QUERY, RetrievalMode.vector_only, top_k=5, use_cache=False)
    assert vector.hits[0].content != ID_CHUNK
    assert vector.hits[-1].content == ID_CHUNK
    assert all(h.fts_rank is None for h in vector.hits)
    # vector_only score = 1 - cosine distance: ~1 for the nearest, -1 for the opposite vector
    assert vector.hits[0].score > 0.9
    assert vector.hits[-1].score == pytest.approx(-1.0, abs=1e-4)

    hybrid = await service.search(QUERY, RetrievalMode.hybrid, top_k=5, use_cache=False)
    assert hybrid.hits[0].content == ID_CHUNK
    assert hybrid.hits[0].fts_rank == 1
    assert hybrid.hits[0].vec_rank == 5  # worst vector rank, rescued by the lexical match

    rerank = await service.search(QUERY, RetrievalMode.hybrid_rerank, top_k=5, use_cache=False)
    assert rerank.hits[0].content == ID_CHUNK  # MockReranker: token overlap with "pol-sec-014"


async def test_rrf_scores_match_hand_computed_values(
    crafted: list[str], async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    _employee()
    hybrid = await service.search(QUERY, RetrievalMode.hybrid, top_k=5, use_cache=False)

    top = hybrid.hits[0]
    # vec rank 5 + fts rank 1 with k=60: 1/65 + 1/61
    assert top.rrf_score == pytest.approx(1 / (RRF_K + 5) + 1 / (RRF_K + 1), rel=1e-9)
    assert top.score == pytest.approx(top.rrf_score)

    decoys = hybrid.hits[1:]
    assert [h.vec_rank for h in decoys] == [1, 2, 3, 4]
    for hit in decoys:
        assert hit.fts_rank is None
        assert hit.vec_rank is not None
        assert hit.rrf_score == pytest.approx(1 / (RRF_K + hit.vec_rank), rel=1e-9)
    scores = [h.rrf_score for h in hybrid.hits]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize("query", ["日本語 ???", "the of and"])
async def test_query_without_lexical_terms_falls_back_to_vector_only(
    query: str, crafted: list[str], async_engine: AsyncEngine
) -> None:
    service = make_service(async_engine)
    _employee()
    result = await service.search(query, RetrievalMode.hybrid, top_k=5, use_cache=False)
    assert len(result.hits) == 5
    assert all(h.fts_rank is None for h in result.hits)
    assert [h.vec_rank for h in result.hits] == [1, 2, 3, 4, 5]
    for hit in result.hits:
        assert hit.rrf_score == pytest.approx(1 / (RRF_K + (hit.vec_rank or 0)))


async def test_timings_and_top_k_cut(crafted: list[str], async_engine: AsyncEngine) -> None:
    service = make_service(async_engine)
    _employee()
    result = await service.search(QUERY, RetrievalMode.hybrid_rerank, top_k=2, use_cache=False)
    assert len(result.hits) == 2
    t = result.timings
    assert t.embed_ms >= 0 and t.sql_ms > 0 and t.rerank_ms >= 0
    assert t.total_ms >= t.embed_ms + t.sql_ms + t.rerank_ms - 1e-6
    assert result.cache_hit is False
    scores = [h.score for h in result.hits]
    assert scores == sorted(scores, reverse=True)
