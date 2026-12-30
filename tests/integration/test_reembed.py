from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings
from app.db.session_sync import build_sync_engine
from app.ingestion.chunker import build_embedding_input
from app.providers.embeddings.mock import MockEmbedder
from app.providers.errors import StartupCheckError
from app.providers.startup_checks import run_startup_checks_sync
from scripts import reembed
from tests.integration.conftest import _alembic_config

pytestmark = pytest.mark.integration

PROBE = ["dimension probe"]


@pytest.fixture
def make_db() -> Iterator[Callable[[int], Engine]]:
    """Create throwaway databases migrated to head at a chosen EMBEDDING_DIM (Alembic 0002)."""
    settings = get_settings()
    sync_url = make_url(settings.DATABASE_URL_SYNC)
    admin = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    created: list[tuple[str, Engine]] = []

    def make(dim: int) -> Engine:
        name = f"rag_reembed_{uuid.uuid4().hex[:10]}"
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        url = sync_url.set(database=name).render_as_string(hide_password=False)
        previous = os.environ.get("EMBEDDING_DIM")
        os.environ["EMBEDDING_DIM"] = str(dim)
        get_settings.cache_clear()
        try:
            command.upgrade(_alembic_config(url), "head")
        finally:
            if previous is None:
                os.environ.pop("EMBEDDING_DIM", None)
            else:
                os.environ["EMBEDDING_DIM"] = previous
            get_settings.cache_clear()
        engine = build_sync_engine(url)
        created.append((name, engine))
        return engine

    yield make

    with admin.connect() as conn:
        for name, engine in created:
            engine.dispose()
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d"),
                {"d": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    admin.dispose()


def _seed(engine: Engine, dim: int = 384, model: str = "mock-384") -> int:
    """Two tenants, two documents, seven chunks embedded with the 'old' mock model."""
    old = MockEmbedder(model_name=model, dim=dim)
    layout = [("acme_corp", "Acme Policy", 4), ("globex", "Globex Handbook", 3)]
    total = 0
    with engine.begin() as conn:
        for tenant, title, n_chunks in layout:
            doc_id = uuid.uuid4()
            conn.execute(
                text("INSERT INTO tenants (id, name) VALUES (:t, :t) ON CONFLICT DO NOTHING"),
                {"t": tenant},
            )
            conn.execute(
                text(
                    "INSERT INTO documents (id, tenant_id, slug, title, filename, content_type, "
                    "size_bytes, sha256, s3_key, allowed_roles, uploaded_by, embedding_model) "
                    "VALUES (:id, :t, :slug, :title, 'f.md', 'text/markdown', 1, :sha, 'k', "
                    "'{employee}', 'alice', :model)"
                ),
                {
                    "id": doc_id,
                    "t": tenant,
                    "slug": f"doc-{tenant}",
                    "title": title,
                    "sha": uuid.uuid4().hex * 2,
                    "model": model,
                },
            )
            for i in range(n_chunks):
                section, content = f"Section {i}", f"{title} content paragraph {i}"
                vec = old.embed_documents([build_embedding_input(title, section, content)])[0]
                conn.execute(
                    text(
                        "INSERT INTO chunks (tenant_id, document_id, allowed_roles, chunk_index, "
                        "page_start, page_end, section_path, content, token_estimate, embedding, "
                        "embedding_model) VALUES (:t, :d, '{employee}', :i, 1, 1, :s, :c, 10, "
                        "CAST(:v AS vector), :m)"
                    ),
                    {
                        "t": tenant,
                        "d": doc_id,
                        "i": i,
                        "s": section,
                        "c": content,
                        "v": reembed._vector_literal(vec),
                        "m": model,
                    },
                )
                total += 1
    return total


def _snapshot(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        return {
            "columns": conn.execute(
                text(
                    "SELECT column_name, udt_name, is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'chunks' ORDER BY ordinal_position"
                )
            ).all(),
            "rows": conn.execute(
                text("SELECT id, embedding::text, embedding_model FROM chunks ORDER BY id")
            ).all(),
            "documents": conn.execute(
                text("SELECT id, embedding_model FROM documents ORDER BY id")
            ).all(),
            "indexes": _index_defs(engine),
        }


def _embedding_dim(engine: Engine) -> int:
    with engine.connect() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass "
                    "AND attname = 'embedding' AND NOT attisdropped"
                )
            ).scalar_one()
        )


def _index_defs(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as conn:
        return [
            (r[0], r[1])
            for r in conn.execute(
                text(
                    "SELECT c.relname, pg_get_indexdef(i.indexrelid) FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid WHERE i.indrelid = 'chunks'::regclass "
                    "ORDER BY c.relname"
                )
            ).all()
        ]


def _migrate(engine: Engine, embedder: MockEmbedder, batch_size: int = 3) -> int:
    return reembed.run(
        engine,
        embedder,
        provider="mock",
        target_model=embedder.model_name,
        target_dim=embedder.dim,
        batch_size=batch_size,
    )


class CrashingEmbedder(MockEmbedder):
    """Embeds `ok_batches` batches, then simulates a process crash."""

    def __init__(self, ok_batches: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.ok_batches = ok_batches
        self.batches = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if texts != PROBE:
            self.batches += 1
            if self.batches > self.ok_batches:
                raise RuntimeError("simulated crash")
        return super().embed_documents(texts)


class RecordingEmbedder(MockEmbedder):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.embedded = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if texts != PROBE:
            self.embedded += len(texts)
        return super().embed_documents(texts)


def test_migrates_384_to_768_and_startup_check_requires_new_dim(
    make_db: Callable[[int], Engine],
) -> None:
    engine = make_db(384)
    total = _seed(engine)
    target = MockEmbedder(model_name="mock-768", dim=768)

    with patch("scripts.reembed.invalidate_tenant_cache") as invalidate:
        assert _migrate(engine, target) == 0
    assert sorted(c.args[0] for c in invalidate.call_args_list) == ["acme_corp", "globex"]

    assert _embedding_dim(engine) == 768
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT d.title, c.section_path, c.content, c.embedding::text AS emb, "
                "c.embedding_model FROM chunks c JOIN documents d ON d.id = c.document_id"
            )
        ).all()
        columns = {
            r[0]
            for r in conn.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_name='chunks'")
            )
        }
        doc_models = set(conn.execute(text("SELECT embedding_model FROM documents")).scalars())
    assert len(rows) == total
    assert {r.embedding_model for r in rows} == {"mock-768"}
    assert doc_models == {"mock-768"}
    assert not {"embedding_new", "embedding_model_new"} & columns
    names = [name for name, _ in _index_defs(engine)]
    assert "ix_chunks_embedding_hnsw" in names
    assert "ix_chunks_embedding_hnsw_new" not in names
    for r in rows:
        expected = target.embed_documents(
            [build_embedding_input(r.title, r.section_path, r.content)]
        )
        assert json.loads(r.emb) == pytest.approx(expected[0], abs=1e-6)

    new_settings = Settings(
        EMBEDDING_DIM=768, EMBEDDING_MODEL="mock-768", EMBEDDING_PROVIDER="mock"
    )
    run_startup_checks_sync(engine=engine, embedder=target, settings=new_settings)
    old_settings = Settings(
        EMBEDDING_DIM=384, EMBEDDING_MODEL="mock-384", EMBEDDING_PROVIDER="mock"
    )
    with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
        run_startup_checks_sync(
            engine=engine,
            embedder=MockEmbedder(model_name="mock-384", dim=384),
            settings=old_settings,
        )

    # a finished migration is a no-op when rerun
    again = RecordingEmbedder(model_name="mock-768", dim=768)
    assert _migrate(engine, again) == 0
    assert again.embedded == 0


def test_dry_run_changes_nothing(make_db: Callable[[int], Engine]) -> None:
    engine = make_db(384)
    _seed(engine)
    before = _snapshot(engine)
    target = RecordingEmbedder(model_name="mock-768", dim=768)

    rc = reembed.run(
        engine,
        target,
        provider="mock",
        target_model="mock-768",
        target_dim=768,
        batch_size=3,
        dry_run=True,
    )

    assert rc == 0
    assert target.embedded == 0
    assert _snapshot(engine) == before


def test_crash_then_rerun_resumes_without_reembedding_finished_rows(
    make_db: Callable[[int], Engine],
) -> None:
    engine = make_db(384)
    total = _seed(engine)  # 7 chunks, batch size 3 -> batches of 3, 3, 1

    with pytest.raises(RuntimeError, match="simulated crash"):
        _migrate(engine, CrashingEmbedder(ok_batches=1, model_name="mock-768", dim=768))

    # crashed state: old column intact and still serving, one batch of new vectors persisted
    assert _embedding_dim(engine) == 384
    plan = reembed.inspect_state(engine)
    assert (plan.helper_dim, plan.remaining) == (768, total - 3)

    resumed = RecordingEmbedder(model_name="mock-768", dim=768)
    assert _migrate(engine, resumed) == 0

    assert resumed.embedded == total - 3
    assert _embedding_dim(engine) == 768
    with engine.connect() as conn:
        models = set(conn.execute(text("SELECT embedding_model FROM chunks")).scalars())
    assert models == {"mock-768"}


def test_wrong_target_dim_is_rejected_before_touching_the_db(
    make_db: Callable[[int], Engine],
) -> None:
    engine = make_db(384)
    _seed(engine)
    before = _snapshot(engine)

    class LyingEmbedder(MockEmbedder):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] * 10 for _ in texts]

    for embedder, target_dim in [
        (MockEmbedder(model_name="mock-768", dim=768), 1024),
        (LyingEmbedder(model_name="mock-lie", dim=768), 768),
    ]:
        with pytest.raises(reembed.ReembedError, match="target-dim"):
            reembed.run(
                engine,
                embedder,
                provider="mock",
                target_model=embedder.model_name,
                target_dim=target_dim,
                batch_size=3,
            )
    assert _snapshot(engine) == before


def test_migrated_schema_matches_alembic_0002_for_the_new_dim(
    make_db: Callable[[int], Engine],
) -> None:
    migrated = make_db(384)
    _seed(migrated)
    _migrate(migrated, MockEmbedder(model_name="mock-768", dim=768))
    canonical = make_db(768)  # fresh install: Alembic 0002 formatted with EMBEDDING_DIM=768

    assert _embedding_dim(migrated) == _embedding_dim(canonical) == 768
    assert _index_defs(migrated) == _index_defs(canonical)
    with migrated.connect() as a, canonical.connect() as b:
        not_null = text(
            "SELECT attnotnull FROM pg_attribute WHERE attrelid = 'chunks'::regclass "
            "AND attname = 'embedding'"
        )
        assert a.execute(not_null).scalar_one() is b.execute(not_null).scalar_one() is True
