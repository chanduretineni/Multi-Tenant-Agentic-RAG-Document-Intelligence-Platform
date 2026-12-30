from __future__ import annotations

import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config import Settings
    from app.providers.llm.base import Usage


def compute_cost(usage: Usage, settings: Settings) -> float:
    """USD cost of one LLM call from per-million-token prices."""
    return (
        usage.prompt_tokens * settings.LLM_PRICE_IN_PER_MTOK
        + usage.completion_tokens * settings.LLM_PRICE_OUT_PER_MTOK
    ) / 1_000_000


@dataclass
class RequestTimings:
    """Per-request timings (``01 §6.5`` ``final.metrics``); durations in milliseconds.

    Stored in a ContextVar so tools and services can add durations without plumbing.
    ``None`` means "not measured" (e.g. ``ttft_ms`` for refusals produced without an LLM call).
    """

    t0: float = field(default_factory=time.perf_counter)
    ttft_ms: float | None = None
    llm_ttft_ms: float | None = None
    embed_ms: float = 0.0
    sql_ms: float = 0.0
    retrieval_ms: float = 0.0
    rerank_ms: float = 0.0
    total_ms: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usd_cost: float = 0.0
    cache_hit: bool = False

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000.0

    def mark_first_token(self) -> float:
        """Record request-start -> first token. Only the first call counts; returns the value."""
        if self.ttft_ms is None:
            self.ttft_ms = self.elapsed_ms()
        return self.ttft_ms

    def add_ms(self, name: str, ms: float) -> None:
        setattr(self, name, getattr(self, name) + ms)

    def add_usage(self, usage: Usage, settings: Settings) -> None:
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.usd_cost += compute_cost(usage, settings)

    def finish(self) -> None:
        self.total_ms = self.elapsed_ms()

    def metrics(self) -> dict[str, Any]:
        return {
            "ttft_ms": self.ttft_ms,
            "llm_ttft_ms": self.llm_ttft_ms,
            "retrieval_ms": self.retrieval_ms,
            "rerank_ms": self.rerank_ms,
            "total_ms": self.total_ms if self.total_ms is not None else self.elapsed_ms(),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "usd_cost": self.usd_cost,
            "cache_hit": self.cache_hit,
        }


request_timings: ContextVar[RequestTimings | None] = ContextVar("request_timings", default=None)


def start_request_timings(
    t0: float | None = None,
) -> tuple[RequestTimings, Token[RequestTimings | None]]:
    timings = RequestTimings() if t0 is None else RequestTimings(t0=t0)
    return timings, request_timings.set(timings)


def get_request_timings() -> RequestTimings | None:
    return request_timings.get()
