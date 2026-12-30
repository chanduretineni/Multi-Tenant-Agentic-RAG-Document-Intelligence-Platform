from __future__ import annotations

import re
import sys
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db.session_sync import build_sync_engine, get_sync_engine
from app.providers.errors import StartupCheckError
from app.providers.factory import build_embedder

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from app.providers.embeddings.base import Embedder

logger = structlog.get_logger(__name__)

HARD_FLOOR_PGVECTOR_VERSION = (0, 8, 0)


def parse_pgvector_version(version_str: str) -> tuple[int, ...]:
    """Parse version string like '0.8.7' or '0.8.7-pg16' into integer tuple."""
    clean = re.split(r"[-+~]", version_str)[0].strip()
    parts = []
    for seg in clean.split("."):
        if seg.isdigit():
            parts.append(int(seg))
        else:
            break
    if not parts:
        raise StartupCheckError(f"Invalid pgvector version string: '{version_str}'")
    return tuple(parts)


def check_pgvector_version(version_str: str, recommended: str = "0.8.7") -> None:
    """Validate that pgvector version meets hard floor (>=0.8.0) and warn if below recommended."""
    current = parse_pgvector_version(version_str)
    if current < HARD_FLOOR_PGVECTOR_VERSION:
        raise StartupCheckError(
            f"pgvector version {version_str} is below required hard floor 0.8.0"
        )
    rec = parse_pgvector_version(recommended)
    if current < rec:
        logger.warning(
            "pgvector_below_recommended",
            current_version=version_str,
            recommended_version=recommended,
        )


def check_embedding_dim_match(
    probe_len: int, embedder_dim: int, settings_dim: int, db_dim: int
) -> None:
    """Verify probe length, embedder.dim, settings.EMBEDDING_DIM, and DB column dim all match."""
    if not (probe_len == embedder_dim == settings_dim == db_dim):
        raise StartupCheckError(
            f"embedding dimension mismatch: probe={probe_len}, embedder={embedder_dim}, "
            f"settings={settings_dim}, db={db_dim}"
        )


def check_embedding_model_consistency(
    distinct_models: list[str], active_model: str, strict: bool = True
) -> None:
    """In strict mode, ensure existing chunks were embedded with the currently active model."""
    if strict:
        for model in distinct_models:
            if model and model != active_model:
                raise StartupCheckError(
                    f"embedding model mismatch in chunks table: found '{model}' "
                    f"but active model is '{active_model}'"
                )


# --- Sync checks ---


def verify_pgvector_version(conn: Connection, recommended: str = "0.8.7") -> str:
    res = conn.execute(
        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    ).scalar()
    if res is None:
        raise StartupCheckError("pgvector extension 'vector' is not installed in database")
    version_str = str(res)
    check_pgvector_version(version_str, recommended)
    return version_str


def get_chunks_embedding_dim_sync(conn: Connection) -> int:
    res = conn.execute(
        text(
            "SELECT atttypmod FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding' AND NOT attisdropped"
        )
    ).scalar()
    if res is None or int(res) <= 0:
        raise StartupCheckError("chunks table or embedding column not found")
    return int(res)


def verify_embedding_dim(
    embedder: Embedder, conn: Connection, settings: Settings | None = None
) -> None:
    cfg = settings or get_settings()
    db_dim = get_chunks_embedding_dim_sync(conn)
    probe_vec = embedder.embed_query("startup_probe")
    check_embedding_dim_match(
        probe_len=len(probe_vec),
        embedder_dim=embedder.dim,
        settings_dim=cfg.EMBEDDING_DIM,
        db_dim=db_dim,
    )


def verify_embedding_model_consistency(
    conn: Connection, embedder: Embedder, strict: bool = True
) -> None:
    rows = (
        conn.execute(
            text("SELECT DISTINCT embedding_model FROM chunks WHERE embedding_model IS NOT NULL")
        )
        .scalars()
        .all()
    )
    check_embedding_model_consistency(list(rows), embedder.model_name, strict=strict)


def run_startup_checks_sync(
    engine: Engine | None = None,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
) -> None:
    cfg = settings or get_settings()
    emb = embedder or build_embedder(cfg)
    eng = engine or get_sync_engine()

    with eng.connect() as conn:
        verify_pgvector_version(conn, cfg.PGVECTOR_RECOMMENDED_VERSION)
        verify_embedding_dim(emb, conn, cfg)
        verify_embedding_model_consistency(conn, emb, strict=cfg.STRICT_EMBEDDING_MODEL)


# --- Async checks ---


async def verify_pgvector_version_async(conn: AsyncConnection, recommended: str = "0.8.7") -> str:
    res = (
        await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
    ).scalar()
    if res is None:
        raise StartupCheckError("pgvector extension 'vector' is not installed in database")
    version_str = str(res)
    check_pgvector_version(version_str, recommended)
    return version_str


async def get_chunks_embedding_dim_async(conn: AsyncConnection) -> int:
    res = (
        await conn.execute(
            text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding' AND NOT attisdropped"
            )
        )
    ).scalar()
    if res is None or int(res) <= 0:
        raise StartupCheckError("chunks table or embedding column not found")
    return int(res)


async def verify_embedding_dim_async(
    embedder: Embedder, conn: AsyncConnection, settings: Settings | None = None
) -> None:
    cfg = settings or get_settings()
    db_dim = await get_chunks_embedding_dim_async(conn)
    probe_vec = await embedder.aembed_query("startup_probe")
    check_embedding_dim_match(
        probe_len=len(probe_vec),
        embedder_dim=embedder.dim,
        settings_dim=cfg.EMBEDDING_DIM,
        db_dim=db_dim,
    )


async def verify_embedding_model_consistency_async(
    conn: AsyncConnection, embedder: Embedder, strict: bool = True
) -> None:
    result = await conn.execute(
        text("SELECT DISTINCT embedding_model FROM chunks WHERE embedding_model IS NOT NULL")
    )
    rows = result.scalars().all()
    check_embedding_model_consistency(list(rows), embedder.model_name, strict=strict)


async def run_startup_checks_async(
    engine: AsyncEngine | None = None,
    embedder: Embedder | None = None,
    settings: Settings | None = None,
) -> None:
    from app.db.session_async import get_async_engine

    cfg = settings or get_settings()
    emb = embedder or build_embedder(cfg)
    eng = engine or get_async_engine()

    async with eng.connect() as conn:
        await verify_pgvector_version_async(conn, cfg.PGVECTOR_RECOMMENDED_VERSION)
        await verify_embedding_dim_async(emb, conn, cfg)
        await verify_embedding_model_consistency_async(conn, emb, strict=cfg.STRICT_EMBEDDING_MODEL)


def main() -> None:
    settings = get_settings()
    engine = build_sync_engine(settings.DATABASE_URL_SYNC)
    try:
        run_startup_checks_sync(engine=engine, settings=settings)
        logger.info("startup_checks_passed")
    except StartupCheckError as e:
        logger.error("startup_check_failed", error=str(e))
        sys.stderr.write(f"StartupCheckError: {e}\n")
        sys.exit(1)
    except Exception as e:
        logger.exception("startup_check_unexpected_error", error=str(e))
        sys.stderr.write(f"StartupCheckError (unexpected): {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
