"""Bulk-load a synthetic multi-tenant corpus for index / cache benchmarks.

Usage:
    python scripts/load_synthetic_corpus.py --tenants 20 --chunks-per-tenant 10000 [--no-index]
    python scripts/load_synthetic_corpus.py --cleanup

Creates ``load_t01..load_tNN`` tenants with synthetic documents and chunks (seeded random unit
vectors + policy-vocabulary text) using psycopg ``COPY``. Runs on the sync driver only.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import time
import uuid

import numpy as np
import psycopg

from app.config import get_settings

INDEX_NAME = "ix_chunks_embedding_hnsw"
CREATE_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} ON chunks "
    "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
)
COPY_SQL = (
    "COPY chunks (id, tenant_id, document_id, chunk_index, page_start, page_end, section_path, "
    "content, allowed_roles, embedding, embedding_model, token_estimate) FROM STDIN"
)
DOCS_PER_TENANT = 10
BATCH_ROWS = 2000
ROLES = "{employee}"

VOCAB = (
    "retention policy requirement procedure approval review schedule standard control "
    "encryption access incident vendor password audit backup privacy leave expense compliance "
    "employee manager security data customer record system report training contract payment "
    "travel device network storage disclosure breach notification period annual quarterly "
    "document archive deletion rotation authentication authorization logging monitoring "
    "exception escalation owner team department confidential personal sensitive public "
    "written signed documented verified approved required prohibited permitted mandatory "
    "within days months years must shall should may applies covers includes excludes "
    "following without prior written consent regulatory legal finance operations support"
).split()
SECTIONS = (
    "Overview",
    "Scope",
    "Responsibilities",
    "Requirements",
    "Procedure",
    "Exceptions",
    "Enforcement",
    "Records",
)


def sync_dsn(url: str) -> str:
    """psycopg wants a plain ``postgresql://`` DSN, not the SQLAlchemy ``+psycopg`` form."""
    return re.sub(r"^postgresql\+\w+://", "postgresql://", url)


def tenant_ids(count: int) -> list[str]:
    return [f"load_t{i:02d}" for i in range(1, count + 1)]


def vector_literal(row: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in row) + "]"


def build_batch(
    rng: np.random.Generator, n: int, dim: int
) -> tuple[list[str], list[str], list[int]]:
    """Return (vector literals, contents, token estimates) for ``n`` synthetic chunks."""
    vecs = rng.standard_normal((n, dim)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    words = rng.integers(0, len(VOCAB), size=(n, 48))
    contents: list[str] = []
    for row in words:
        toks = [VOCAB[i] for i in row]
        sentences = [" ".join(toks[j : j + 16]).capitalize() + "." for j in range(0, 48, 16)]
        contents.append(" ".join(sentences))
    return [vector_literal(v) for v in vecs], contents, [len(c.split()) for c in contents]


def ensure_tenants_and_documents(
    cur: psycopg.Cursor, tenants: list[str], model: str
) -> dict[str, list[uuid.UUID]]:
    docs: dict[str, list[uuid.UUID]] = {}
    for tenant in tenants:
        cur.execute(
            "INSERT INTO tenants (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
            (tenant, f"Load tenant {tenant}"),
        )
        for d in range(1, DOCS_PER_TENANT + 1):
            slug = f"load-doc-{d:02d}"
            sha = hashlib.sha256(f"{tenant}:{slug}".encode()).hexdigest()
            cur.execute(
                "INSERT INTO documents (tenant_id, slug, title, filename, content_type, "
                "size_bytes, sha256, s3_key, allowed_roles, uploaded_by, page_count, "
                "embedding_model, ingested_at) "
                "VALUES (%s, %s, %s, %s, 'text/markdown', 0, %s, %s, %s, 'loadtest', 1, %s, now()) "
                "ON CONFLICT (tenant_id, slug) DO NOTHING",
                (
                    tenant,
                    slug,
                    f"Load doc {d}",
                    f"{slug}.md",
                    sha,
                    f"load/{tenant}/{slug}.md",
                    ["employee"],
                    model,
                ),
            )
        cur.execute(
            "SELECT id FROM documents WHERE tenant_id = %s AND slug LIKE 'load-doc-%%' "
            "ORDER BY slug",
            (tenant,),
        )
        docs[tenant] = [r[0] for r in cur.fetchall()]
    return docs


def load_tenant(
    cur: psycopg.Cursor,
    tenant: str,
    doc_ids: list[uuid.UUID],
    chunks: int,
    seed: int,
    tenant_idx: int,
    dim: int,
    model: str,
) -> None:
    rng = np.random.default_rng([seed, tenant_idx])
    per_doc = -(-chunks // len(doc_ids))
    with cur.copy(COPY_SQL) as copy:
        for start in range(0, chunks, BATCH_ROWS):
            n = min(BATCH_ROWS, chunks - start)
            vecs, contents, tokens = build_batch(rng, n, dim)
            for k in range(n):
                i = start + k
                doc_idx, chunk_idx = divmod(i, per_doc)
                page = chunk_idx // 4 + 1
                section = f"{SECTIONS[chunk_idx % len(SECTIONS)]} > Clause {chunk_idx % 50 + 1}"
                copy.write_row(
                    (
                        uuid.uuid4(),
                        tenant,
                        doc_ids[doc_idx],
                        chunk_idx,
                        page,
                        page,
                        section,
                        contents[k],
                        ROLES,
                        vecs[k],
                        model,
                        tokens[k],
                    )
                )


def print_index_size(cur: psycopg.Cursor) -> None:
    cur.execute("SELECT to_regclass(%s)", (INDEX_NAME,))
    row = cur.fetchone()
    if row is None or row[0] is None:
        print(f"{INDEX_NAME}: not present")
        return
    cur.execute(f"SELECT pg_size_pretty(pg_relation_size('{INDEX_NAME}'))")
    size_row = cur.fetchone()
    print(f"{INDEX_NAME} size: {size_row[0] if size_row else 'unknown'}")


def cleanup(conn: psycopg.Connection) -> None:
    pattern = "^load_t[0-9]+$"
    with conn.cursor() as cur:
        for table in (
            "compliance_tickets",
            "chat_threads",
            "dead_letter_jobs",
            "ingestion_jobs",
            "chunks",
            "documents",
            "api_keys",
        ):
            # table names come from the fixed tuple above
            cur.execute(f"DELETE FROM {table} WHERE tenant_id ~ %s", (pattern,))  # noqa: S608
            print(f"deleted {cur.rowcount} rows from {table}")
        cur.execute("DELETE FROM tenants WHERE id ~ %s", (pattern,))
        print(f"deleted {cur.rowcount} rows from tenants")
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenants", type=int, default=20)
    parser.add_argument("--chunks-per-tenant", type=int, default=10000)
    parser.add_argument(
        "--no-index", action="store_true", help=f"skip creating (keep dropped) {INDEX_NAME}"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cleanup", action="store_true", help="remove load_t* tenants and exit")
    args = parser.parse_args(argv)

    settings = get_settings()
    with psycopg.connect(sync_dsn(settings.DATABASE_URL_SYNC)) as conn:
        if args.cleanup:
            cleanup(conn)
            return 0

        tenants = tenant_ids(args.tenants)
        with conn.cursor() as cur:
            docs = ensure_tenants_and_documents(cur, tenants, settings.EMBEDDING_MODEL)
            todo: list[tuple[int, str]] = []
            for idx, tenant in enumerate(tenants):
                cur.execute("SELECT count(*) FROM chunks WHERE tenant_id = %s", (tenant,))
                row = cur.fetchone()
                existing = int(row[0]) if row else 0
                if existing == args.chunks_per_tenant:
                    print(f"{tenant}: {existing} chunks already loaded, skipping")
                else:
                    todo.append((idx, tenant))
        conn.commit()

        if todo:
            # Loading into a live HNSW index is far slower than building it afterwards.
            conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
            conn.commit()
            t0 = time.perf_counter()
            for idx, tenant in todo:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM chunks WHERE tenant_id = %s", (tenant,))
                    load_tenant(
                        cur,
                        tenant,
                        docs[tenant],
                        args.chunks_per_tenant,
                        args.seed,
                        idx,
                        settings.EMBEDDING_DIM,
                        settings.EMBEDDING_MODEL,
                    )
                conn.commit()
                print(f"{tenant}: loaded {args.chunks_per_tenant} chunks")
            print(f"COPY total: {time.perf_counter() - t0:.1f}s")
            with conn.cursor() as cur:
                cur.execute("ANALYZE chunks")
            conn.commit()

        with conn.cursor() as cur:
            if not args.no_index:
                t0 = time.perf_counter()
                cur.execute(CREATE_INDEX_SQL)
                conn.commit()
                print(f"{INDEX_NAME} build: {time.perf_counter() - t0:.1f}s")
            print_index_size(cur)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
