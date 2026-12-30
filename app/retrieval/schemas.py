from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class RetrievalMode(StrEnum):
    vector_only = "vector_only"
    hybrid = "hybrid"
    hybrid_rerank = "hybrid_rerank"


class RetrievalHit(BaseModel):
    chunk_id: str
    doc_slug: str
    doc_title: str
    page_start: int
    page_end: int
    section_path: str
    # Reranker score in hybrid_rerank mode, else RRF score (vector_only: 1 - cosine distance).
    score: float
    rrf_score: float
    vec_rank: int | None = None
    fts_rank: int | None = None
    content: str


class RetrievalTimings(BaseModel):
    embed_ms: float = 0.0
    sql_ms: float = 0.0
    rerank_ms: float = 0.0
    total_ms: float = 0.0


class RetrievalResult(BaseModel):
    mode: RetrievalMode
    cache_hit: bool = False
    timings: RetrievalTimings
    hits: list[RetrievalHit]
