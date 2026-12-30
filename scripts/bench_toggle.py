"""Toggle benchmark state: HNSW index on/off and Redis cache flush.

Usage:
    python scripts/bench_toggle.py --hnsw off --flush-cache
    python scripts/bench_toggle.py --hnsw on
    python scripts/bench_toggle.py --flush-cache

``--hnsw on`` uses ``CREATE INDEX CONCURRENTLY`` (autocommit) with the exact definition of
Alembic ``0002``. ``--flush-cache`` runs ``FLUSHDB`` on the cache database (``REDIS_CACHE_URL``).
"""

from __future__ import annotations

import argparse
import re
import time

import psycopg
import redis

from app.config import get_settings

INDEX_NAME = "ix_chunks_embedding_hnsw"
CREATE_SQL = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} ON chunks "
    "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
)


def set_hnsw(dsn: str, state: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        if state == "off":
            conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
            print(f"{INDEX_NAME}: dropped")
            return
        t0 = time.perf_counter()
        conn.execute(CREATE_SQL)
        print(f"{INDEX_NAME} build: {time.perf_counter() - t0:.1f}s")
        row = conn.execute(f"SELECT pg_size_pretty(pg_relation_size('{INDEX_NAME}'))").fetchone()
        print(f"{INDEX_NAME} size: {row[0] if row else 'unknown'}")


def flush_cache(url: str) -> None:
    client = redis.Redis.from_url(url)
    try:
        client.flushdb()
    finally:
        client.close()
    print(f"FLUSHDB done on {url}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hnsw", choices=["on", "off"], default=None)
    parser.add_argument("--flush-cache", action="store_true")
    args = parser.parse_args(argv)
    if args.hnsw is None and not args.flush_cache:
        parser.error("nothing to do: pass --hnsw on|off and/or --flush-cache")

    settings = get_settings()
    if args.hnsw is not None:
        dsn = re.sub(r"^postgresql\+\w+://", "postgresql://", settings.DATABASE_URL_SYNC)
        set_hnsw(dsn, args.hnsw)
    if args.flush_cache:
        flush_cache(settings.REDIS_CACHE_URL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
