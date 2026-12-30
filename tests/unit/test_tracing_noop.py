from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import structlog
from structlog.testing import capture_logs

from app.config import Settings
from app.observability.tracing import (
    NoopTracer,
    SafeTracer,
    build_tracer,
    get_tracer,
    set_tracer,
)

pytestmark = pytest.mark.unit


class ExplodingTracer:
    """Every operation raises, both on enter and on exit."""

    @contextmanager
    def _boom(self) -> Iterator[Any]:
        raise RuntimeError("tracer down")
        yield  # pragma: no cover

    def trace(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def span(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def generation(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def score(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("tracer down")

    def flush(self) -> None:
        raise RuntimeError("tracer down")


class ExitFailsTracer:
    class _Handle:
        def update(self, **fields: Any) -> None:
            raise RuntimeError("update failed")

    class _CM:
        def __enter__(self) -> Any:
            return ExitFailsTracer._Handle()

        def __exit__(self, *exc: Any) -> None:
            raise RuntimeError("exit failed")

    def span(self, name: str, input: Any = None) -> Any:
        return self._CM()


@pytest.fixture(autouse=True)
def _restore_tracer() -> Iterator[None]:
    yield
    set_tracer(NoopTracer())


def test_default_tracer_is_noop_and_accepts_every_call() -> None:
    tracer = get_tracer()
    assert isinstance(tracer.inner, NoopTracer)
    with tracer.trace("t", user_id="u", session_id="s", tags=["a"], metadata={"k": "v"}) as t:
        t.update(output="x")
        with tracer.span("s1", input={"q": 1}) as s:
            s.update(output={"ms": 1.0})
        with tracer.generation("g", "model-x", [{"role": "user", "content": "hi"}]) as g:
            g.update(usage_details={"input": 1, "output": 2})
        tracer.score("refused", 0)
    tracer.flush()


def test_build_tracer_disabled_returns_noop() -> None:
    settings = Settings(LANGFUSE_ENABLED=False)
    assert isinstance(build_tracer(settings), NoopTracer)


def test_set_tracer_wraps_in_safe_tracer_once() -> None:
    set_tracer(NoopTracer())
    first = get_tracer()
    set_tracer(first)
    assert get_tracer() is first
    assert isinstance(first, SafeTracer)


def test_raising_tracer_is_swallowed_and_logged_at_warning() -> None:
    set_tracer(ExplodingTracer())
    tracer = get_tracer()
    executed: list[str] = []
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        with tracer.trace("t") as t:
            t.update(output=1)
            with tracer.span("s") as s:
                s.update(output=2)
                with tracer.generation("g", "m", []):
                    executed.append("body")
        tracer.score("x", 1.0)
        tracer.flush()
    assert executed == ["body"]
    warnings = [e for e in logs if e["event"] == "tracing_error"]
    assert warnings
    assert all(e["log_level"] == "warning" for e in warnings)


def test_exit_and_update_failures_are_swallowed() -> None:
    set_tracer(ExitFailsTracer())  # type: ignore[arg-type]
    with capture_logs() as logs:
        with get_tracer().span("s") as s:
            s.update(output=1)
    assert {e["op"] for e in logs if e["event"] == "tracing_error"} == {"update", "span"}


def test_body_exception_propagates_through_tracer() -> None:
    set_tracer(ExplodingTracer())
    with pytest.raises(ValueError, match="real error"), get_tracer().span("s"):
        raise ValueError("real error")
    set_tracer(NoopTracer())
    with pytest.raises(ValueError, match="real error"), get_tracer().span("s"):
        raise ValueError("real error")


def test_tracing_module_is_sync_import_safe() -> None:
    code = (
        "import sys, app.observability.tracing, app.observability.timings;"
        "bad=[m for m in ('asyncpg','redis.asyncio','app.db.session_async') if m in sys.modules];"
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
