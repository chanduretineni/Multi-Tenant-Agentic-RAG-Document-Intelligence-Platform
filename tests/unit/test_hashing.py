from __future__ import annotations

import io

import pytest

from app.core.errors import PayloadTooLarge
from app.core.hashing import normalize_query, roles_hash, sha256_stream, slugify

pytestmark = pytest.mark.unit


def test_sha256_stream() -> None:
    data = b"Hello, Agentic RAG Platform!"
    stream = io.BytesIO(data)
    digest, size = sha256_stream(stream, max_bytes=1024)
    assert size == len(data)
    assert len(digest) == 64


def test_sha256_stream_payload_too_large() -> None:
    data = b"x" * 1024
    stream = io.BytesIO(data)
    with pytest.raises(PayloadTooLarge, match="File size exceeds maximum allowed upload size"):
        sha256_stream(stream, max_bytes=512)


def test_roles_hash_deterministic() -> None:
    h1 = roles_hash(["legal", "hr_admin", "employee"])
    h2 = roles_hash(["employee", "legal", "hr_admin"])
    assert h1 == h2
    assert len(h1) == 16


def test_normalize_query() -> None:
    assert normalize_query("   What is the   PASSWORD policy?  ") == "what is the password policy?"


def test_slugify() -> None:
    assert slugify("Acme InfoSec Policy (v1.2)") == "acme-infosec-policy-v1-2"
    assert slugify("---") == "document"
