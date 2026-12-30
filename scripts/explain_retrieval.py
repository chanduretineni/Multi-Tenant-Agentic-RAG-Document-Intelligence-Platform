"""EXPLAIN (ANALYZE, BUFFERS) of the retrieval SQL with the same binds and scan settings.

Usage:
    python scripts/explain_retrieval.py --tenant acme_corp --roles employee \
        --query "password rotation POL-SEC-014" --mode hybrid

Look for ``Index Scan using ix_chunks_embedding_hnsw`` and ``Bitmap Index Scan on
ix_chunks_content_tsv``. On tiny tables the planner may legitimately choose the tenant btree.
"""

from __future__ import annotations

import argparse

from sqlalchemy import text

from app.config import get_settings
from app.core.context import AuthContext, get_auth_context, set_auth_context
from app.core.hashing import normalize_query
from app.db.session_sync import session_scope
from app.providers.factory import build_embedder
from app.retrieval.query_text import build_or_tsquery
from app.retrieval.sql import (
    HYBRID_SQL,
    SET_SCAN_CONFIG_SQL,
    VECTOR_ONLY_SQL,
    scan_config_params,
    search_params,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--roles", required=True, help="comma-separated, e.g. employee,legal")
    parser.add_argument("--query", required=True)
    parser.add_argument("--mode", choices=["hybrid", "vector_only", "both"], default="both")
    parser.add_argument("--top-n", type=int, default=None, help="default: FINAL_TOP_K")
    args = parser.parse_args(argv)

    settings = get_settings()
    roles = frozenset(r.strip() for r in args.roles.split(",") if r.strip())
    set_auth_context(AuthContext(sub="explain-script", tenant_id=args.tenant, roles=roles))
    ctx = get_auth_context()

    query = normalize_query(args.query)
    qvec = build_embedder(settings).embed_query(query)
    tsq = build_or_tsquery(query)
    top_n = args.top_n or settings.FINAL_TOP_K
    params = search_params(
        tenant_id=ctx.tenant_id,
        roles=sorted(ctx.roles),
        qvec=qvec,
        tsq=tsq,
        cand_k=max(settings.RETRIEVAL_CANDIDATE_K, top_n),
        top_n=top_n,
        rrf_k=settings.RRF_K,
    )

    runs: list[tuple[str, str]] = []
    if args.mode in ("hybrid", "both"):
        runs.append(("HYBRID_SQL", HYBRID_SQL))
    if args.mode in ("vector_only", "both"):
        runs.append(("VECTOR_ONLY_SQL", VECTOR_ONLY_SQL))

    print(f"tenant={ctx.tenant_id} roles={sorted(ctx.roles)} tsq={tsq!r} top_n={top_n}")
    with session_scope() as session:
        # Same transaction-local scan settings as ChunkRepository.search.
        session.execute(
            text(SET_SCAN_CONFIG_SQL),
            scan_config_params(settings.HNSW_EF_SEARCH, settings.HNSW_MAX_SCAN_TUPLES),
        )
        for name, sql in runs:
            run_params = {k: v for k, v in params.items() if k != "tsq" or name == "HYBRID_SQL"}
            print(f"\n=== EXPLAIN (ANALYZE, BUFFERS) {name} ===")
            for line in session.execute(
                text("EXPLAIN (ANALYZE, BUFFERS) " + sql), run_params
            ).scalars():
                print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
