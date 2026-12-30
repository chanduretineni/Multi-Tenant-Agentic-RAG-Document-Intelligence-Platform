"""Deterministic citation extraction and validation against the retrieved chunks."""

from __future__ import annotations

import re
from typing import Any

from app.agent.schemas import Citation

CITATION_RE = re.compile(r"\[([a-z0-9][a-z0-9\-]*):(\d+)\]")


def extract_citations(text: str) -> list[tuple[str, int]]:
    return [(m.group(1), int(m.group(2))) for m in CITATION_RE.finditer(text)]


def allowed_citations(retrieved: list[dict[str, Any]]) -> list[Citation]:
    """One entry per (document, page) covered by a retrieved chunk, in retrieval order."""
    seen: dict[tuple[str, int], Citation] = {}
    for hit in retrieved:
        for page in range(hit["page_start"], hit["page_end"] + 1):
            seen.setdefault((hit["doc_slug"], page), Citation(doc=hit["doc_slug"], page=page))
    return list(seen.values())


def validate_citations(text: str, retrieved: list[dict[str, Any]]) -> list[Citation] | None:
    """Unique citations in first-use order, or ``None`` if none exist or any is not allowed."""
    cited = extract_citations(text)
    allowed = {(c.doc, c.page) for c in allowed_citations(retrieved)}
    if not cited or any(c not in allowed for c in cited):
        return None
    return [Citation(doc=d, page=p) for d, p in dict.fromkeys(cited)]
