"""Re-embed every chunk with a new embedding model / dimension and swap it in atomically.

Usage:
    python scripts/reembed.py --provider mock --target-model mock-768 --target-dim 768 --dry-run
    python scripts/reembed.py --provider openai --target-model text-embedding-3-small \\
        --target-dim 1536

Stop the worker (and uploads) before running: chunks written with the old embedding during the
migration would not be re-embedded (Stage C refuses to swap while any chunk lacks a new vector).

Stages (01 / P1-T12):
  A  add `embedding_new` / `embedding_model_new`, re-embed in resumable keyset batches
  B  `CREATE INDEX CONCURRENTLY` on the new column and verify nothing is left unembedded
  C  one transaction under `ACCESS EXCLUSIVE`: swap columns and indexes, update models
  D  bump every tenant's cache version and print the env changes the services need
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

from app.config import Settings, get_settings
from app.db.session_sync import build_sync_engine
from app.ingestion.chunker import build_embedding_input
from app.ingestion.pipeline import invalidate_tenant_cache
from app.providers.embeddings.base import Embedder
from app.providers.factory import build_embedder

NEW_INDEX = "ix_chunks_embedding_hnsw_new"
FINAL_INDEX = "ix_chunks_embedding_hnsw"
SUPPORTED_DIMS = (384, 768, 1024, 1536)


class ReembedError(RuntimeError):
    """The migration cannot proceed safely."""


@dataclass(frozen=True)
class Plan:
    total_chunks: int
    current_dim: int
    current_models: list[str]
    helper_dim: int | None  # dim of a leftover `embedding_new` column from an interrupted run
    remaining: int  # chunks still without a new embedding

    def already_migrated(self, target_model: str, target_dim: int) -> bool:
        return (
            self.helper_dim is None
            and self.current_dim == target_dim
            and set(self.current_models) <= {target_model}
        )


def build_target_embedder(provider: str, model: str, dim: int) -> Embedder:
    """Build the target embedder with the same factory the app uses."""
    cfg: Settings = get_settings().model_copy(
        update={"EMBEDDING_PROVIDER": provider, "EMBEDDING_MODEL": model, "EMBEDDING_DIM": dim}
    )
    return build_embedder(cfg)


def verify_target_embedder(embedder: Embedder, target_dim: int) -> None:
    """Fail before touching the DB unless the embedder really produces `target_dim` vectors."""
    probe = embedder.embed_documents(["dimension probe"])
    actual = len(probe[0]) if probe else 0
    if actual != target_dim or embedder.dim != target_dim:
        raise ReembedError(
            f"target embedder produces {actual}-dim vectors (embedder.dim={embedder.dim}), "
            f"but --target-dim is {target_dim}"
        )


def _column_dim(conn: Connection, column: str) -> int | None:
    value = conn.execute(
        text(
            "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass "
            "AND attname = :c AND NOT attisdropped"
        ),
        {"c": column},
    ).scalar()
    return None if value is None else int(value)


def inspect_state(engine: Engine) -> Plan:
    with engine.connect() as conn:
        current_dim = _column_dim(conn, "embedding")
        if current_dim is None:
            raise ReembedError("chunks.embedding column not found; run alembic upgrade head")
        helper_dim = _column_dim(conn, "embedding_new")
        total = int(conn.execute(text("SELECT count(*) FROM chunks")).scalar_one())
        models = list(
            conn.execute(text("SELECT DISTINCT embedding_model FROM chunks")).scalars().all()
        )
        remaining = total
        if helper_dim is not None:
            remaining = int(
                conn.execute(
                    text("SELECT count(*) FROM chunks WHERE embedding_new IS NULL")
                ).scalar_one()
            )
    return Plan(total, current_dim, models, helper_dim, remaining)


def _vector_literal(vec: Sequence[float]) -> str:
    return "[" + ",".join(format(x, ".9g") for x in vec) + "]"


def stage_a(engine: Engine, embedder: Embedder, target_dim: int, batch_size: int) -> int:
    """Idempotent, resumable: embed every chunk whose `embedding_new` is still NULL."""
    with engine.begin() as conn:
        existing = _column_dim(conn, "embedding_new")
        if existing is not None and existing != target_dim:
            raise ReembedError(
                f"leftover chunks.embedding_new has dim {existing}, not {target_dim}; "
                "drop it (and index ix_chunks_embedding_hnsw_new) or rerun with that dimension"
            )
        conn.execute(
            text(
                "ALTER TABLE chunks "
                f"ADD COLUMN IF NOT EXISTS embedding_new vector({int(target_dim)}), "
                "ADD COLUMN IF NOT EXISTS embedding_model_new text"
            )
        )

    done = 0
    last_id = uuid.UUID(int=0)
    while True:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT c.id, d.title, c.section_path, c.content FROM chunks c "
                    "JOIN documents d ON d.id = c.document_id "
                    "WHERE c.embedding_new IS NULL AND c.id > :last ORDER BY c.id LIMIT :batch"
                ),
                {"last": last_id, "batch": batch_size},
            ).all()
        if not rows:
            return done
        inputs = [build_embedding_input(r.title, r.section_path, r.content) for r in rows]
        vectors = embedder.embed_documents(inputs)
        if len(vectors) != len(rows) or any(len(v) != target_dim for v in vectors):
            raise ReembedError("embedder returned an unexpected number or size of vectors")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE chunks SET embedding_new = CAST(:vec AS vector), "
                    "embedding_model_new = :model WHERE id = :id"
                ),
                [
                    {"vec": _vector_literal(v), "model": embedder.model_name, "id": r.id}
                    for r, v in zip(rows, vectors, strict=True)
                ],
            )
        last_id = rows[-1].id
        done += len(rows)
        print(f"  stage A: {done} chunks embedded", flush=True)


def stage_b(engine: Engine) -> None:
    """Build the new HNSW index without blocking writers and verify nothing is left behind."""
    with engine.connect() as raw:
        conn = raw.execution_options(isolation_level="AUTOCOMMIT")
        valid = conn.execute(
            text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n"
            ),
            {"n": NEW_INDEX},
        ).scalar()
        if valid is False:  # left over from an interrupted CONCURRENTLY build
            conn.execute(text(f"DROP INDEX CONCURRENTLY {NEW_INDEX}"))
            valid = None
        if valid is None:
            conn.execute(
                text(
                    f"CREATE INDEX CONCURRENTLY {NEW_INDEX} ON chunks "
                    "USING hnsw (embedding_new vector_cosine_ops) "
                    "WITH (m = 16, ef_construction = 64)"
                )
            )
        nulls = int(
            conn.execute(
                text("SELECT count(*) FROM chunks WHERE embedding_new IS NULL")
            ).scalar_one()
        )
    if nulls:
        raise ReembedError(f"{nulls} chunks still have no new embedding; rerun the script")


def stage_c(engine: Engine, target_model: str) -> list[str]:
    """Swap columns and indexes in one transaction; returns the affected tenant ids."""
    with engine.begin() as conn:
        conn.execute(text("LOCK TABLE chunks IN ACCESS EXCLUSIVE MODE"))
        nulls = int(
            conn.execute(
                text("SELECT count(*) FROM chunks WHERE embedding_new IS NULL")
            ).scalar_one()
        )
        if nulls:
            raise ReembedError(f"{nulls} chunks were written during the migration; rerun")
        conn.execute(text(f"DROP INDEX IF EXISTS {FINAL_INDEX}"))
        conn.execute(text("ALTER TABLE chunks DROP COLUMN embedding"))
        conn.execute(text("ALTER TABLE chunks RENAME COLUMN embedding_new TO embedding"))
        conn.execute(text(f"ALTER INDEX {NEW_INDEX} RENAME TO {FINAL_INDEX}"))
        conn.execute(text("ALTER TABLE chunks ALTER COLUMN embedding SET NOT NULL"))
        conn.execute(text("UPDATE chunks SET embedding_model = embedding_model_new"))
        conn.execute(text("ALTER TABLE chunks DROP COLUMN embedding_model_new"))
        conn.execute(
            text(
                "UPDATE documents SET embedding_model = :m "
                "WHERE id IN (SELECT DISTINCT document_id FROM chunks)"
            ),
            {"m": target_model},
        )
        return list(conn.execute(text("SELECT DISTINCT tenant_id FROM chunks")).scalars().all())


def stage_d(tenants: Sequence[str], provider: str, model: str, dim: int) -> None:
    """Invalidate tenant caches (stub until P2-T04) and print the required env changes."""
    for tenant_id in tenants:
        invalidate_tenant_cache(tenant_id)
    print("\nRe-embedding complete. Update the environment of the API and worker:")
    print(f"  EMBEDDING_PROVIDER={provider}")
    print(f"  EMBEDDING_MODEL={model}")
    print(f"  EMBEDDING_DIM={dim}")
    print("Then recreate the services so they pick it up (startup refuses the old values):")
    print("  docker compose up -d --force-recreate api worker beat   # or restart host processes")


def run(
    engine: Engine,
    embedder: Embedder,
    *,
    provider: str,
    target_model: str,
    target_dim: int,
    batch_size: int,
    dry_run: bool = False,
) -> int:
    verify_target_embedder(embedder, target_dim)
    plan = inspect_state(engine)
    print(
        f"chunks: {plan.total_chunks}; current dim {plan.current_dim}, models "
        f"{plan.current_models or '[]'}; target {target_model} ({target_dim}); "
        f"left to embed: {plan.remaining}"
        + (f"; resuming (embedding_new dim {plan.helper_dim})" if plan.helper_dim else "")
    )
    if plan.already_migrated(target_model, target_dim):
        print("Nothing to do: chunks already use the target model and dimension.")
        return 0
    if dry_run:
        print("Dry run: no changes made.")
        return 0

    stage_a(engine, embedder, target_dim, batch_size)
    stage_b(engine)
    tenants = stage_c(engine, target_model)
    stage_d(tenants, provider, target_model, target_dim)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target-model", required=True)
    parser.add_argument("--target-dim", required=True, type=int, choices=SUPPORTED_DIMS)
    parser.add_argument(
        "--provider", choices=["local", "openai", "mock"], default=settings.EMBEDDING_PROVIDER
    )
    parser.add_argument("--batch-size", type=int, default=settings.EMBED_BATCH_SIZE)
    parser.add_argument("--dry-run", action="store_true", help="verify and report; change nothing")
    parser.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = parser.parse_args(argv)

    try:
        embedder = build_target_embedder(args.provider, args.target_model, args.target_dim)
        verify_target_embedder(embedder, args.target_dim)  # before any DB access
        engine = build_sync_engine(settings.DATABASE_URL_SYNC)
        try:
            if not (args.dry_run or args.yes):
                answer = input(
                    f"Re-embed all chunks with {args.target_model} ({args.target_dim} dims)? "
                    "Workers must be stopped. Type 'yes' to continue: "
                )
                if answer.strip().lower() != "yes":
                    print("Aborted.")
                    return 1
            return run(
                engine,
                embedder,
                provider=args.provider,
                target_model=args.target_model,
                target_dim=args.target_dim,
                batch_size=args.batch_size,
                dry_run=args.dry_run,
            )
        finally:
            engine.dispose()
    except ReembedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
