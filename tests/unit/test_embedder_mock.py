from __future__ import annotations

import math

import pytest

from app.providers.embeddings.mock import MockEmbedder

pytestmark = pytest.mark.unit


def test_mock_embedder_dim() -> None:
    for dim in (384, 768, 1536):
        embedder = MockEmbedder(dim=dim)
        vec = embedder.embed_query("hello world")
        assert len(vec) == dim


def test_mock_embedder_unit_norm() -> None:
    embedder = MockEmbedder(dim=384)
    for text in ("policy document", "access control", "HR guidelines", ""):
        vec = embedder.embed_query(text)
        norm = math.sqrt(sum(x * x for x in vec))
        assert math.isclose(norm, 1.0, rel_tol=1e-5)


def test_mock_embedder_determinism() -> None:
    embedder1 = MockEmbedder(dim=384)
    embedder2 = MockEmbedder(dim=384)

    text = "Section 4.2: Password policy requires 16 characters"
    vec1 = embedder1.embed_query(text)
    vec2 = embedder2.embed_query(text)
    assert vec1 == vec2

    # Different text must produce different vector
    vec3 = embedder1.embed_query("Different text")
    assert vec1 != vec3


def test_mock_embedder_batch_documents() -> None:
    embedder = MockEmbedder(dim=384)
    texts = ["doc one", "doc two", "doc three"]
    docs_vecs = embedder.embed_documents(texts)

    assert len(docs_vecs) == 3
    for i, t in enumerate(texts):
        assert docs_vecs[i] == embedder.embed_query(t)


@pytest.mark.asyncio
async def test_mock_embedder_async_query() -> None:
    embedder = MockEmbedder(dim=384)
    text = "async query test"
    sync_vec = embedder.embed_query(text)
    async_vec = await embedder.aembed_query(text)
    assert sync_vec == async_vec
