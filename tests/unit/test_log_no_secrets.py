from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from structlog.testing import capture_logs

from app.auth import middleware
from app.auth.jwt_auth import issue_jwt
from app.auth.middleware import AuthContextMiddleware, RequestIdMiddleware
from app.config import get_settings
from app.core.context import AuthContext, get_auth_context
from app.core.errors import Unauthenticated
from app.observability.request_scope import observed_request
from app.observability.tracing import NoopTracer, set_tracer

pytestmark = pytest.mark.unit

API_KEY = "rag_live_SECRETKEYVALUE0123456789abcdef"


class _Session:
    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


class PayloadRecorder:
    """Tracer that records every payload it receives (the data Langfuse would be sent)."""

    def __init__(self) -> None:
        self.payloads: list[Any] = []

    def trace(self, name: str, user_id: Any = None, session_id: Any = None, tags: Any = None,
              metadata: Any = None) -> Any:  # fmt: skip
        self.payloads.append(("trace", name, user_id, session_id, tags, metadata))
        return NoopTracer().trace(name)

    def span(self, name: str, input: Any = None) -> Any:
        self.payloads.append(("span", name, input))
        return NoopTracer().span(name)

    def generation(self, name: str, model: str, input: Any = None) -> Any:
        self.payloads.append(("generation", name, model, input))
        return NoopTracer().generation(name, model)

    def score(self, name: str, value: float) -> None:
        self.payloads.append(("score", name, value))

    def flush(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _restore_tracer() -> Iterator[None]:
    yield
    set_tracer(NoopTracer())


def _build_app() -> FastAPI:
    app = FastAPI()

    @app.post("/probe")
    async def probe(request: Request) -> dict[str, str]:
        ctx = get_auth_context()
        with observed_request(
            name="probe",
            request_id=request.state.request_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.sub,
            thread_id=None,
            mode="hybrid_rerank",
        ):
            pass
        return {"ok": "1"}

    app.add_middleware(AuthContextMiddleware, session_factory=lambda: lambda: _Session())
    app.add_middleware(RequestIdMiddleware)
    return app


async def test_credentials_never_reach_logs_or_trace_payloads(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fake_resolve(session: Any, raw_key: str) -> AuthContext:
        if raw_key != API_KEY:
            raise Unauthenticated("Invalid API key")
        return AuthContext(sub="svc", tenant_id="acme_corp", roles=frozenset({"employee"}))

    monkeypatch.setattr(middleware, "resolve_api_key", fake_resolve)
    recorder = PayloadRecorder()
    set_tracer(recorder)
    settings = get_settings()
    jwt_value = issue_jwt(
        sub="alice", tenant_id="acme_corp", roles=["employee"], ttl_minutes=30, settings=settings
    )
    bad_jwt = jwt_value[:-4] + "AAAA"
    other_key = "rag_live_WRONGKEYVALUE9876543210fedcba"
    secrets = [jwt_value, bad_jwt, API_KEY, other_key, settings.JWT_SECRET]

    caplog.set_level(logging.DEBUG)
    structlog.contextvars.clear_contextvars()
    transport = ASGITransport(app=_build_app())
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            ok_jwt = await client.post("/probe", headers={"Authorization": f"Bearer {jwt_value}"})
            ok_key = await client.post("/probe", headers={"X-API-Key": API_KEY})
            bad_token = await client.post("/probe", headers={"Authorization": f"Bearer {bad_jwt}"})
            bad_key = await client.post("/probe", headers={"X-API-Key": other_key})
            both = await client.post(
                "/probe", headers={"Authorization": f"Bearer {jwt_value}", "X-API-Key": API_KEY}
            )

    assert (ok_jwt.status_code, ok_key.status_code) == (200, 200)
    assert {bad_token.status_code, bad_key.status_code, both.status_code} == {401}
    events = [e["event"] for e in logs]
    assert events.count("request_summary") == 2
    assert "auth_failed" in events

    haystack = "\n".join(
        [
            json.dumps(logs, default=str),
            caplog.text,
            json.dumps(recorder.payloads, default=str),
            *(r.text for r in (ok_jwt, ok_key, bad_token, bad_key, both)),
        ]
    )
    for secret in secrets:
        assert secret not in haystack
    assert recorder.payloads  # the probe really went through the tracer
