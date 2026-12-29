from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.errors import (
    Forbidden,
    NotFound,
    PayloadTooLarge,
    RateLimited,
    Unauthenticated,
    register_exception_handlers,
)

pytestmark = pytest.mark.unit


def test_app_error_handlers():
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/unauth")
    def unauth_route():
        raise Unauthenticated("Token missing")

    @app.get("/forbidden")
    def forbidden_route():
        raise Forbidden("Role not allowed")

    @app.get("/not-found")
    def not_found_route():
        raise NotFound("Doc 42 not found")

    @app.get("/payload-too-large")
    def payload_route():
        raise PayloadTooLarge("File exceeds 25MB")

    @app.get("/rate-limited")
    def rate_limit_route():
        raise RateLimited(retry_after_s=15, message="Too many requests")

    client = TestClient(app)

    # 401
    resp = client.get("/unauth", headers={"X-Request-ID": "req-401"})
    assert resp.status_code == 401
    data = resp.json()
    assert data["error"]["code"] == "unauthorized"
    assert data["error"]["message"] == "Token missing"
    assert data["error"]["request_id"] == "req-401"

    # 403
    resp = client.get("/forbidden", headers={"X-Request-ID": "req-403"})
    assert resp.status_code == 403
    data = resp.json()
    assert data["error"]["code"] == "forbidden"

    # 404
    resp = client.get("/not-found", headers={"X-Request-ID": "req-404"})
    assert resp.status_code == 404
    data = resp.json()
    assert data["error"]["code"] == "not_found"

    # 413
    resp = client.get("/payload-too-large", headers={"X-Request-ID": "req-413"})
    assert resp.status_code == 413
    data = resp.json()
    assert data["error"]["code"] == "payload_too_large"

    # 429
    resp = client.get("/rate-limited", headers={"X-Request-ID": "req-429"})
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "15"
    data = resp.json()
    assert data["error"]["code"] == "rate_limited"
    assert data["error"]["message"] == "Too many requests"
