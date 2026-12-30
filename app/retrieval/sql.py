"""Static retrieval SQL (``01 §8``). Constants only: never compose these strings with user data.

Every ``chunks`` read applies ``tenant_id = :tenant_id AND c.allowed_roles && ...`` inside the
candidate CTEs (before any scoring/ranking) and again on the final fetch. Only
``app/retrieval/repository.py::ChunkRepository`` executes these for search, with ``:tenant_id`` and
``:roles`` taken from ``get_auth_context()``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

SET_SCAN_CONFIG_SQL = (
    "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true), "
    "set_config('hnsw.ef_search', :ef, true), "
    "set_config('hnsw.max_scan_tuples', :mst, true)"
)

HYBRID_SQL = """
WITH vec AS MATERIALIZED (
  SELECT id, ROW_NUMBER() OVER (ORDER BY dist) AS rnk
  FROM (
    SELECT c.id, c.embedding <=> CAST(:qvec AS vector) AS dist
    FROM chunks c
    WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :cand_k
  ) s
),
fts AS MATERIALIZED (
  SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id) AS rnk
  FROM (
    SELECT c.id, ts_rank_cd(c.content_tsv, q.tsq) AS score
    FROM chunks c, (SELECT to_tsquery('english', :tsq) AS tsq) q
    WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
      AND c.content_tsv @@ q.tsq
    ORDER BY score DESC
    LIMIT :cand_k
  ) s
),
fused AS (
  SELECT COALESCE(v.id, f.id) AS id,
         COALESCE(1.0 / (:rrf_k + v.rnk), 0) + COALESCE(1.0 / (:rrf_k + f.rnk), 0) AS rrf_score,
         v.rnk AS vec_rank, f.rnk AS fts_rank
  FROM vec v FULL OUTER JOIN fts f ON v.id = f.id
)
SELECT c.id, c.document_id, d.slug, d.title, c.page_start, c.page_end, c.section_path, c.content,
       fused.rrf_score, fused.vec_rank, fused.fts_rank
FROM fused
JOIN chunks c ON c.id = fused.id
JOIN documents d ON d.id = c.document_id
WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
ORDER BY fused.rrf_score DESC, c.id
LIMIT :top_n
"""

# The `vec` CTE alone (same ACL, same scan settings). Also exposes the cosine distance and a
# single-list RRF score (used when a hybrid query has no usable lexical terms); `fts_rank` is NULL.
VECTOR_ONLY_SQL = """
WITH vec AS MATERIALIZED (
  SELECT id, dist, ROW_NUMBER() OVER (ORDER BY dist, id) AS rnk
  FROM (
    SELECT c.id, c.embedding <=> CAST(:qvec AS vector) AS dist
    FROM chunks c
    WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
    ORDER BY c.embedding <=> CAST(:qvec AS vector)
    LIMIT :cand_k
  ) s
)
SELECT c.id, c.document_id, d.slug, d.title, c.page_start, c.page_end, c.section_path, c.content,
       1.0 / (:rrf_k + vec.rnk) AS rrf_score, vec.rnk AS vec_rank,
       CAST(NULL AS bigint) AS fts_rank, vec.dist AS vec_dist
FROM vec
JOIN chunks c ON c.id = vec.id
JOIN documents d ON d.id = c.document_id
WHERE c.tenant_id = :tenant_id AND c.allowed_roles && CAST(:roles AS text[])
ORDER BY vec.dist, c.id
LIMIT :top_n
"""

SEARCH_SQL_ALLOWLIST: frozenset[str] = frozenset({HYBRID_SQL, VECTOR_ONLY_SQL})


def vector_literal(vec: Sequence[float]) -> str:
    """pgvector text form (``[0.1,0.2,...]``); bound as text and cast, so no asyncpg codec."""
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"


def scan_config_params(ef_search: int, max_scan_tuples: int) -> dict[str, str]:
    return {"ef": str(ef_search), "mst": str(max_scan_tuples)}


def search_params(
    *,
    tenant_id: str,
    roles: Sequence[str],
    qvec: Sequence[float],
    tsq: str,
    cand_k: int,
    top_n: int,
    rrf_k: int,
) -> dict[str, Any]:
    """Bind parameters shared by ``HYBRID_SQL`` / ``VECTOR_ONLY_SQL`` (and the EXPLAIN script)."""
    return {
        "qvec": vector_literal(qvec),
        "tenant_id": tenant_id,
        "roles": list(roles),
        "tsq": tsq,
        "cand_k": cand_k,
        "top_n": top_n,
        "rrf_k": rrf_k,
    }
