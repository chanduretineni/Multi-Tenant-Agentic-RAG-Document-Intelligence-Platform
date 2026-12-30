from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import BinaryIO

from app.core.errors import PayloadTooLarge


def sha256_stream(fileobj: BinaryIO, max_bytes: int) -> tuple[str, int]:
    """Compute SHA-256 and total byte count in one pass.

    Raises PayloadTooLarge if the stream exceeds max_bytes.
    """
    hasher = hashlib.sha256()
    total_bytes = 0
    chunk_size = 64 * 1024

    while True:
        chunk = fileobj.read(chunk_size)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            max_mb = max_bytes // (1024 * 1024)
            raise PayloadTooLarge(f"File size exceeds maximum allowed upload size of {max_mb} MB")
        hasher.update(chunk)

    return hasher.hexdigest(), total_bytes


def roles_hash(roles: Iterable[str]) -> str:
    """Produce a deterministic 16-hex hash of sorted canonical role names."""
    canonical = ",".join(sorted({r.strip().lower() for r in roles if r.strip()}))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def normalize_query(query: str) -> str:
    """Normalize query text for cache keys and search comparisons."""
    return re.sub(r"\s+", " ", query.strip().lower())


def slugify(text: str) -> str:
    """Convert filename or title to URL-safe alphanumeric slug."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "document"
