"""Tracing facade (Langfuse or no-op) with fail-safe wrappers.

Sync-import-safe on purpose: no asyncpg / redis.asyncio / session_async imports, so the Celery
worker and ingestion code may import it. Instrumentation always goes through ``get_tracer()``,
which returns a ``SafeTracer``: every exception raised by the tracer implementation or the Langfuse
SDK is logged at WARNING and swallowed, so a tracing outage never breaks or stalls a request.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING, Any, Protocol

import structlog

if TYPE_CHECKING:
    from app.config import Settings

_MAX_ATTR_LEN = 200  # Langfuse propagated attributes must be <= 200 chars


class ObservationHandle(Protocol):
    """Handle yielded by ``trace/span/generation``; fields follow Langfuse ``update()`` kwargs."""

    def update(self, **fields: Any) -> None: ...


class Tracer(Protocol):
    def trace(
        self,
        name: str,
        user_id: str | None = None,
        session_id: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AbstractContextManager[ObservationHandle]: ...

    def span(self, name: str, input: Any = None) -> AbstractContextManager[ObservationHandle]: ...

    def generation(
        self, name: str, model: str, input: Any = None
    ) -> AbstractContextManager[ObservationHandle]: ...

    def score(self, name: str, value: float) -> None: ...

    def flush(self) -> None: ...


class _NoopHandle:
    def update(self, **fields: Any) -> None:
        return None


_NOOP_HANDLE = _NoopHandle()


class NoopTracer:
    """Default tracer (``LANGFUSE_ENABLED=false``)."""

    @contextmanager
    def trace(
        self,
        name: str,
        user_id: str | None = None,
        session_id: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[ObservationHandle]:
        yield _NOOP_HANDLE

    @contextmanager
    def span(self, name: str, input: Any = None) -> Iterator[ObservationHandle]:
        yield _NOOP_HANDLE

    @contextmanager
    def generation(self, name: str, model: str, input: Any = None) -> Iterator[ObservationHandle]:
        yield _NOOP_HANDLE

    def score(self, name: str, value: float) -> None:
        return None

    def flush(self) -> None:
        return None


class _LangfuseHandle:
    def __init__(self, observation: Any) -> None:
        self._observation = observation

    def update(self, **fields: Any) -> None:
        self._observation.update(**fields)


class LangfuseTracer:
    """Langfuse Python SDK v5 (OpenTelemetry based): ``start_as_current_observation``."""

    def __init__(self, public_key: str, secret_key: str, host: str, client: Any = None) -> None:
        if client is None:
            from langfuse import Langfuse

            client = Langfuse(public_key=public_key, secret_key=secret_key, host=host, timeout=5)
        self._client = client

    @contextmanager
    def trace(
        self,
        name: str,
        user_id: str | None = None,
        session_id: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[ObservationHandle]:
        from langfuse import propagate_attributes

        attrs = {k: str(v)[:_MAX_ATTR_LEN] for k, v in (metadata or {}).items() if v is not None}
        with (
            propagate_attributes(
                user_id=user_id,
                session_id=session_id,
                tags=[t[:_MAX_ATTR_LEN] for t in tags] if tags else None,
                metadata=attrs or None,
                trace_name=name,
            ),
            self._client.start_as_current_observation(name=name, as_type="span") as obs,
        ):
            yield _LangfuseHandle(obs)

    @contextmanager
    def span(self, name: str, input: Any = None) -> Iterator[ObservationHandle]:
        with self._client.start_as_current_observation(
            name=name, as_type="span", input=input
        ) as obs:
            yield _LangfuseHandle(obs)

    @contextmanager
    def generation(self, name: str, model: str, input: Any = None) -> Iterator[ObservationHandle]:
        # Not "current": generations are opened inside async generators (stream_chat), where
        # attaching/detaching an OTel context across yields is unsafe. They have no children.
        obs = self._client.start_observation(
            name=name, as_type="generation", model=model, input=input
        )
        try:
            yield _LangfuseHandle(obs)
        finally:
            obs.end()

    def score(self, name: str, value: float) -> None:
        self._client.score_current_trace(name=name, value=float(value))

    def flush(self) -> None:
        self._client.flush()


def _warn(what: str, exc: BaseException) -> None:
    # Fresh logger per call: never cached with stale processors.
    structlog.get_logger(__name__).warning(
        "tracing_error", op=what, error_class=type(exc).__name__, error=str(exc)
    )


class _SafeHandle:
    def __init__(self, inner: ObservationHandle) -> None:
        self._inner = inner

    def update(self, **fields: Any) -> None:
        try:
            self._inner.update(**fields)
        except Exception as exc:
            _warn("update", exc)


@contextmanager
def _guard(
    what: str, factory: Callable[[], AbstractContextManager[ObservationHandle]]
) -> Iterator[ObservationHandle]:
    """Run a tracer context manager so tracer errors never reach the request.

    Exceptions raised by the *body* are re-raised untouched.
    """
    cm: AbstractContextManager[ObservationHandle] | None = None
    handle: ObservationHandle = _NOOP_HANDLE
    try:
        cm = factory()
        handle = _SafeHandle(cm.__enter__())
    except Exception as exc:
        _warn(what, exc)
        cm = None
    try:
        yield handle
    except BaseException as body_exc:
        if cm is not None:
            try:
                cm.__exit__(*sys.exc_info())
            except Exception as exit_exc:
                if exit_exc is not body_exc:
                    _warn(what, exit_exc)
        raise
    else:
        if cm is not None:
            try:
                cm.__exit__(None, None, None)
            except Exception as exc:
                _warn(what, exc)


class SafeTracer:
    """Wraps any ``Tracer``; swallows and logs every tracer exception."""

    def __init__(self, inner: Tracer) -> None:
        self.inner = inner

    def trace(
        self,
        name: str,
        user_id: str | None = None,
        session_id: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AbstractContextManager[ObservationHandle]:
        return _guard("trace", lambda: self.inner.trace(name, user_id, session_id, tags, metadata))

    def span(self, name: str, input: Any = None) -> AbstractContextManager[ObservationHandle]:
        return _guard("span", lambda: self.inner.span(name, input))

    def generation(
        self, name: str, model: str, input: Any = None
    ) -> AbstractContextManager[ObservationHandle]:
        return _guard("generation", lambda: self.inner.generation(name, model, input))

    def score(self, name: str, value: float) -> None:
        try:
            self.inner.score(name, value)
        except Exception as exc:
            _warn("score", exc)

    def flush(self) -> None:
        try:
            self.inner.flush()
        except Exception as exc:
            _warn("flush", exc)


def build_tracer(settings: Settings) -> Tracer:
    """``LangfuseTracer`` when enabled and configured, else ``NoopTracer`` (never raises)."""
    if not settings.LANGFUSE_ENABLED:
        return NoopTracer()
    try:
        return LangfuseTracer(
            settings.LANGFUSE_PUBLIC_KEY, settings.LANGFUSE_SECRET_KEY, settings.LANGFUSE_HOST
        )
    except Exception as exc:
        _warn("init", exc)
        return NoopTracer()


_active: SafeTracer = SafeTracer(NoopTracer())


def set_tracer(tracer: Tracer) -> None:
    global _active
    _active = tracer if isinstance(tracer, SafeTracer) else SafeTracer(tracer)


def get_tracer() -> SafeTracer:
    return _active
