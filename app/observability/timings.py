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
    intent: str | None = None
    refused: bool | None = None
    citation_valid: bool | None = None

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

    def to_log_dict(
        self,
        *,
        request_id: str | None,
        tenant_id: str | None,
        thread_id: str | None,
        mode: str | None,
    ) -> dict[str, Any]:
        """Fields of the one-per-request ``request_summary`` log line (``01 §6.5``)."""
        return {
            "request_id": request_id,
            "tenant_id": tenant_id,
            "thread_id": thread_id,
            "intent": self.intent,
            "mode": mode,
            "cache_hit": self.cache_hit,
            "retrieval_ms": self.retrieval_ms,
            "rerank_ms": self.rerank_ms,
            "llm_ttft_ms": self.llm_ttft_ms,
            "ttft_ms": self.ttft_ms,
            "total_ms": self.total_ms if self.total_ms is not None else self.elapsed_ms(),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "usd_cost": self.usd_cost,
            "refused": bool(self.refused),
        }


@dataclass
class IngestionTimings:
    """Per-job stage durations (ms) filled by ``process_job`` for ``ingestion_job_summary``."""

    parse_ms: float = 0.0
    embed_ms: float = 0.0
    db_ms: float = 0.0
    chunks: int = 0

    def to_log_dict(
        self, *, job_id: str, tenant_id: str, attempts: int, status: str
    ) -> dict[str, Any]:
        return {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "attempts": attempts,
            "parse_ms": self.parse_ms,
            "embed_ms": self.embed_ms,
            "db_ms": self.db_ms,
            "chunks": self.chunks,
            "status": status,
        }


request_timings: ContextVar[RequestTimings | None] = ContextVar("request_timings", default=None)


def start_request_timings(
    t0: float | None = None,
) -> tuple[RequestTimings, Token[RequestTimings | None]]:
    timings = RequestTimings() if t0 is None else RequestTimings(t0=t0)
    return timings, request_timings.set(timings)


def get_request_timings() -> RequestTimings | None:
    return request_timings.get()
