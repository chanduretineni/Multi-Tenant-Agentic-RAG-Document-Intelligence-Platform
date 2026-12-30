"""Pure load-test helpers (no Locust import) so unit tests can exercise them directly."""

from __future__ import annotations

import bisect
import itertools
import json
import random
import time
from typing import Any

# Words shared with the synthetic corpus vocabulary (scripts/load_synthetic_corpus.py) so the
# generated queries match ``content_tsv`` of the loaded chunks.
QUERY_TOPICS = (
    "retention",
    "encryption",
    "access",
    "incident",
    "vendor",
    "password",
    "audit",
    "backup",
    "privacy",
    "leave",
    "expense",
    "compliance",
)
QUERY_QUALIFIERS = (
    "policy",
    "requirement",
    "procedure",
    "approval",
    "review",
    "schedule",
    "standard",
    "control",
)


def make_query(index: int) -> str:
    """Deterministic, distinct natural-language query for pool slot ``index``."""
    topic = QUERY_TOPICS[index % len(QUERY_TOPICS)]
    qualifier = QUERY_QUALIFIERS[(index // len(QUERY_TOPICS)) % len(QUERY_QUALIFIERS)]
    round_no = index // (len(QUERY_TOPICS) * len(QUERY_QUALIFIERS))
    suffix = f" revision {round_no}" if round_no else ""
    return f"{topic} {qualifier}{suffix}"


class ZipfQuerySampler:
    """Deterministic Zipf(alpha) sampler over ``pool_size`` ranks (rank 0 is the most popular)."""

    def __init__(self, pool_size: int, seed: int = 42, alpha: float = 1.1) -> None:
        if pool_size < 1:
            raise ValueError("pool_size must be >= 1")
        self.pool_size = pool_size
        self._rng = random.Random(seed)  # noqa: S311 - load-test sampling, not security
        weights = [1.0 / ((rank + 1) ** alpha) for rank in range(pool_size)]
        self._cumulative = list(itertools.accumulate(weights))

    def sample(self) -> int:
        point = self._rng.random() * self._cumulative[-1]
        return min(bisect.bisect_left(self._cumulative, point), self.pool_size - 1)

    def sample_query(self) -> str:
        return make_query(self.sample())


class SSEParser:
    """Incremental SSE line parser fed one decoded line at a time (no trailing newline).

    Tracks ``event:`` / ``data:`` frames; a blank line dispatches the frame. Timestamps come from
    ``now`` (``time.perf_counter`` seconds) and are reported relative to ``start``.
    """

    def __init__(self, start: float | None = None) -> None:
        self.start = time.perf_counter() if start is None else start
        self.ttft_ms: float | None = None
        self.total_ms: float | None = None
        self.error: str | None = None
        self.usd_cost: float | None = None
        self.done = False
        self._event = "message"
        self._data: list[str] = []

    def feed_line(self, line: str, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        if line == "":
            self._dispatch(now)
        elif line.startswith(":"):
            return  # comment / keep-alive ping
        elif line.startswith("event:"):
            self._event = line[len("event:") :].strip()
        elif line.startswith("data:"):
            self._data.append(line[len("data:") :].strip())

    def finish(self, now: float | None = None) -> None:
        """Dispatch a pending frame when the stream ends without a trailing blank line."""
        self._dispatch(time.perf_counter() if now is None else now)

    def _dispatch(self, now: float) -> None:
        event, data = self._event, "\n".join(self._data)
        pending = bool(self._data) or event != "message"
        self._event, self._data = "message", []
        if not pending:
            return
        elapsed_ms = (now - self.start) * 1000.0
        if event == "token":
            if self.ttft_ms is None:
                self.ttft_ms = elapsed_ms
        elif event == "done":
            self.done = True
            self.total_ms = elapsed_ms
        elif event == "error":
            self.error = data or "error"
        elif event == "final":
            self.usd_cost = _extract_usd_cost(data)


def _extract_usd_cost(data: str) -> float | None:
    try:
        payload: Any = json.loads(data)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    metrics = payload.get("metrics")
    if not isinstance(metrics, dict):
        return None
    cost = metrics.get("usd_cost")
    return float(cost) if isinstance(cost, (int, float)) else None
