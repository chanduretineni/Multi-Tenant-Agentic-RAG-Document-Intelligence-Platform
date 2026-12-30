from __future__ import annotations

import pytest

from app.providers.errors import StartupCheckError
from app.providers.startup_checks import (
    check_embedding_dim_match,
    check_embedding_model_consistency,
    check_pgvector_version,
    parse_pgvector_version,
)

pytestmark = pytest.mark.unit


def test_parse_pgvector_version() -> None:
    assert parse_pgvector_version("0.8.7") == (0, 8, 7)
    assert parse_pgvector_version("0.8.7-pg16") == (0, 8, 7)
    assert parse_pgvector_version("1.0.0") == (1, 0, 0)
    assert parse_pgvector_version("0.8.0") == (0, 8, 0)


def test_check_pgvector_version_hard_floor() -> None:
    # 0.8.0 or higher is valid
    check_pgvector_version("0.8.0", recommended="0.8.7")
    check_pgvector_version("0.8.7", recommended="0.8.7")
    check_pgvector_version("1.0.0", recommended="0.8.7")

    # < 0.8.0 must raise StartupCheckError
    with pytest.raises(StartupCheckError, match="below required hard floor 0.8.0"):
        check_pgvector_version("0.7.4", recommended="0.8.7")
    with pytest.raises(StartupCheckError, match="below required hard floor 0.8.0"):
        check_pgvector_version("0.5.1", recommended="0.8.7")


def test_check_embedding_dim_match_matrix() -> None:
    # All 4 match: passes
    check_embedding_dim_match(probe_len=384, embedder_dim=384, settings_dim=384, db_dim=384)
    check_embedding_dim_match(probe_len=1536, embedder_dim=1536, settings_dim=1536, db_dim=1536)

    # Probe mismatch
    with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
        check_embedding_dim_match(probe_len=384, embedder_dim=1536, settings_dim=1536, db_dim=1536)

    # Embedder dim mismatch
    with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
        check_embedding_dim_match(probe_len=384, embedder_dim=768, settings_dim=384, db_dim=384)

    # Settings dim mismatch
    with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
        check_embedding_dim_match(probe_len=384, embedder_dim=384, settings_dim=1536, db_dim=384)

    # DB dim mismatch
    with pytest.raises(StartupCheckError, match="embedding dimension mismatch"):
        check_embedding_dim_match(probe_len=384, embedder_dim=384, settings_dim=384, db_dim=1536)


def test_check_embedding_model_consistency() -> None:
    active = "BAAI/bge-small-en-v1.5"

    # Matching models in strict mode: passes
    check_embedding_model_consistency([active], active, strict=True)
    check_embedding_model_consistency([], active, strict=True)

    # Mismatch in strict mode: raises
    with pytest.raises(StartupCheckError, match="embedding model mismatch"):
        check_embedding_model_consistency(["text-embedding-3-small"], active, strict=True)

    # Mismatch in non-strict mode: passes
    check_embedding_model_consistency(["text-embedding-3-small"], active, strict=False)
