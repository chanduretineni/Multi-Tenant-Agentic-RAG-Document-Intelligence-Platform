from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from structlog.testing import capture_logs

from app.ingestion.pipeline import IngestionTimings
from app.observability.request_scope import observed_request
from app.observability.timings import get_request_timings
from app.observability.tracing import NoopTracer, set_tracer
from app.worker import tasks
from app.worker.job_state import ClaimedJob

pytestmark = pytest.mark.unit

REQUEST_FIELDS = {
    "request_id",
    "tenant_id",
    "thread_id",
    "intent",
    "mode",
    "cache_hit",
    "retrieval_ms",
    "rerank_ms",
    "llm_ttft_ms",
    "ttft_ms",
    "total_ms",
    "prompt_tokens",
    "completion_tokens",
    "usd_cost",
    "refused",
}
INGESTION_FIELDS = {
    "job_id",
    "tenant_id",
    "attempts",
    "parse_ms",
    "embed_ms",
    "db_ms",
    "chunks",
    "status",
}


class RecordingTracer:
    def __init__(self) -> None:
        self.scores: dict[str, float] = {}
        self.traces: list[dict[str, Any]] = []

    def trace(self, name: str, user_id: Any = None, session_id: Any = None, tags: Any = None,
              metadata: Any = None) -> Any:  # fmt: skip
        self.traces.append(
            {
                "name": name,
                "user_id": user_id,
                "session_id": session_id,
                "tags": tags,
                "metadata": metadata,
            }  # fmt: skip
        )
        return NoopTracer().trace(name)

    def span(self, name: str, input: Any = None) -> Any:
        return NoopTracer().span(name)

    def generation(self, name: str, model: str, input: Any = None) -> Any:
        return NoopTracer().generation(name, model)

    def score(self, name: str, value: float) -> None:
        self.scores[name] = value

    def flush(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _restore_tracer() -> Iterator[None]:
    yield
    set_tracer(NoopTracer())


def test_request_summary_has_every_required_field() -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id="req-1", tenant_id="acme_corp")
    recorder = RecordingTracer()
    set_tracer(recorder)
    try:
        with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
            with observed_request(
                name="chat.stream",
                request_id="req-1",
                tenant_id="acme_corp",
                user_id="alice",
                thread_id="thread-1",
                mode="hybrid_rerank",
            ) as timings:
                assert get_request_timings() is timings
                timings.intent = "document_qa"
                timings.refused = False
                timings.citation_valid = True
                timings.prompt_tokens = 11
                timings.completion_tokens = 7
                timings.usd_cost = 0.5
                timings.retrieval_ms = 3.0
                timings.mark_first_token()
    finally:
        structlog.contextvars.clear_contextvars()

    assert get_request_timings() is None
    summaries = [e for e in logs if e["event"] == "request_summary"]
    assert len(summaries) == 1
    line = summaries[0]
    assert REQUEST_FIELDS <= set(line)
    assert line["request_id"] == "req-1"
    assert line["tenant_id"] == "acme_corp"
    assert line["thread_id"] == "thread-1"
    assert line["intent"] == "document_qa"
    assert line["mode"] == "hybrid_rerank"
    assert line["prompt_tokens"] == 11
    assert line["completion_tokens"] == 7
    assert line["usd_cost"] == 0.5
    assert line["refused"] is False
    assert line["ttft_ms"] is not None
    assert line["total_ms"] >= line["ttft_ms"]

    assert recorder.traces[0]["user_id"] == "alice"
    assert recorder.traces[0]["session_id"] == "thread-1"
    assert recorder.traces[0]["tags"] == ["tenant:acme_corp", "mode:hybrid_rerank"]
    assert recorder.traces[0]["metadata"] == {"request_id": "req-1"}
    assert recorder.scores["refused"] == 0.0
    assert recorder.scores["citation_valid"] == 1.0
    assert recorder.scores["ttft_ms"] == line["ttft_ms"]
    assert recorder.scores["total_ms"] == line["total_ms"]


def test_request_summary_emitted_even_when_body_raises() -> None:
    with capture_logs() as logs, pytest.raises(RuntimeError):
        with observed_request(
            name="retrieval.search",
            request_id=None,
            tenant_id="acme_corp",
            user_id="alice",
            thread_id=None,
            mode="vector_only",
        ):
            raise RuntimeError("boom")
    line = next(e for e in logs if e["event"] == "request_summary")
    assert REQUEST_FIELDS <= set(line)
    assert line["refused"] is False
    assert line["ttft_ms"] is None  # not measured: no first token


def test_ingestion_job_summary_has_every_required_field(monkeypatch: pytest.MonkeyPatch) -> None:
    job_id = uuid.uuid4()
    job = ClaimedJob(id=job_id, tenant_id="globex", document_id=uuid.uuid4(), attempts=2)
    timings = IngestionTimings(parse_ms=1.5, embed_ms=2.5, db_ms=3.5, chunks=4)
    with capture_logs() as logs:
        monkeypatch.setattr(tasks, "logger", structlog.get_logger("test"))
        tasks.log_ingestion_job_summary(timings, job, "COMPLETED")
    line = next(e for e in logs if e["event"] == "ingestion_job_summary")
    assert INGESTION_FIELDS <= set(line)
    assert line["job_id"] == str(job_id)
    assert line["tenant_id"] == "globex"
    assert line["attempts"] == 2
    assert (line["parse_ms"], line["embed_ms"], line["db_ms"], line["chunks"]) == (1.5, 2.5, 3.5, 4)
    assert line["status"] == "COMPLETED"
