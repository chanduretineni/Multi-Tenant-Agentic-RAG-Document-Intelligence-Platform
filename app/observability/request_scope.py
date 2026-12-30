"""Per-request observability scope: timings ContextVar, trace and ``request_summary`` log."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import structlog

from app.observability.timings import RequestTimings, request_timings, start_request_timings
from app.observability.tracing import Tracer, get_tracer


def _attach_scores(tracer: Tracer, timings: RequestTimings) -> None:
    scores: dict[str, float | None] = {
        "refused": None if timings.refused is None else float(timings.refused),
        "citation_valid": None if timings.citation_valid is None else float(timings.citation_valid),
        "ttft_ms": timings.ttft_ms,
        "total_ms": timings.total_ms,
    }
    for name, value in scores.items():
        if value is not None:
            tracer.score(name, value)


@contextmanager
def observed_request(
    *,
    name: str,
    request_id: str | None,
    tenant_id: str,
    user_id: str,
    thread_id: str | None,
    mode: str,
    t0: float | None = None,
) -> Iterator[RequestTimings]:
    """Open request timings and a trace; on exit attach scores and log ``request_summary``.

    ``tenant_id``/``request_id`` are passed explicitly (not read from structlog contextvars) so the
    line is complete even when emitted from a streaming body after the middleware has unbound them.
    """
    tracer = get_tracer()
    timings, token = start_request_timings(t0)
    try:
        with tracer.trace(
            name,
            user_id=user_id,
            session_id=thread_id,
            tags=[f"tenant:{tenant_id}", f"mode:{mode}"],
            metadata={"request_id": request_id},
        ):
            try:
                yield timings
            finally:
                if timings.total_ms is None:
                    timings.finish()
                _attach_scores(tracer, timings)
    finally:
        request_timings.reset(token)
        structlog.get_logger(__name__).info(
            "request_summary",
            **timings.to_log_dict(
                request_id=request_id, tenant_id=tenant_id, thread_id=thread_id, mode=mode
            ),
        )
