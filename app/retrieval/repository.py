"""The only module that executes retrieval SQL against ``chunks`` (ADR-1/ADR-5).

``tenant_id`` and ``roles`` come exclusively from ``get_auth_context()``; they are never
parameters of ``search`` and no permission filtering happens in Python after the query.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core.context import get_auth_context
from app.retrieval.schemas import RetrievalHit
from app.retrieval.sql import (
    HYBRID_SQL,
    SEARCH_SQL_ALLOWLIST,
    SET_SCAN_CONFIG_SQL,
    VECTOR_ONLY_SQL,
    scan_config_params,
    search_params,
)


class ChunkRepository:
    def __init__(self, session: AsyncSession, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()

    async def search(
        self,
        mode_sql: str,
        qvec: list[float],
        tsq: str,
        cand_k: int,
        top_n: int,
    ) -> list[RetrievalHit]:
        """Run ``HYBRID_SQL`` or ``VECTOR_ONLY_SQL`` scoped to the caller's tenant and roles.

        A hybrid query with an empty ``tsq`` falls back to the vector-only statement
        (``fts_rank`` NULL, ``score`` = single-list RRF).
        """
        ctx = get_auth_context()  # raises Unauthenticated before any SQL is built or sent
        if mode_sql not in SEARCH_SQL_ALLOWLIST:
            raise ValueError("mode_sql must be HYBRID_SQL or VECTOR_ONLY_SQL")
        vector_mode = mode_sql == VECTOR_ONLY_SQL
        use_vector_sql = vector_mode or not tsq
        run_sql = VECTOR_ONLY_SQL if use_vector_sql else HYBRID_SQL

        params = search_params(
            tenant_id=ctx.tenant_id,
            roles=sorted(ctx.roles),
            qvec=qvec,
            tsq=tsq,
            cand_k=cand_k,
            top_n=top_n,
            rrf_k=self._settings.RRF_K,
        )
        if use_vector_sql:
            del params["tsq"]

        # First statement of the transaction: scan settings are transaction-local (is_local=true).
        await self._session.execute(
            text(SET_SCAN_CONFIG_SQL),
            scan_config_params(self._settings.HNSW_EF_SEARCH, self._settings.HNSW_MAX_SCAN_TUPLES),
        )
        rows = (await self._session.execute(text(run_sql), params)).mappings().all()
        return [_to_hit(row, vector_mode=vector_mode) for row in rows]


def _to_hit(row: Any, *, vector_mode: bool) -> RetrievalHit:
    rrf = float(row["rrf_score"])
    score = 1.0 - float(row["vec_dist"]) if vector_mode else rrf
    return RetrievalHit(
        chunk_id=str(row["id"]),
        doc_slug=row["slug"],
        doc_title=row["title"],
        page_start=row["page_start"],
        page_end=row["page_end"],
        section_path=row["section_path"],
        score=score,
        rrf_score=rrf,
        vec_rank=None if row["vec_rank"] is None else int(row["vec_rank"]),
        fts_rank=None if row["fts_rank"] is None else int(row["fts_rank"]),
        content=row["content"],
    )
