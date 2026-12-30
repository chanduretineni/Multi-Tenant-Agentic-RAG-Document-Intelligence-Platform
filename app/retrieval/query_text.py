"""Query text helpers for the lexical (tsquery) leg of hybrid retrieval."""

from __future__ import annotations

import re

# Whitelist tokenizer: only these characters can ever reach ``to_tsquery`` (no operators/quotes).
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]*", re.ASCII)
MAX_TOKENS = 32
MAX_TOKEN_CHARS = 64


def build_or_tsquery(query: str) -> str:
    """Return ``tok1 | tok2 | ...`` for ``to_tsquery('english', ...)``, or ``""`` if nothing usable.

    OR semantics so natural-language questions do not return zero rows. An empty result means the
    caller must skip the lexical CTE and run vector-only (``fts_rank`` stays NULL).
    """
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _TOKEN.finditer(query):
        token = match.group(0)[:MAX_TOKEN_CHARS].rstrip("-_")
        key = token.lower()
        if not token or key in seen:
            continue
        seen.add(key)
        tokens.append(token)
        if len(tokens) >= MAX_TOKENS:
            break
    return " | ".join(tokens)
