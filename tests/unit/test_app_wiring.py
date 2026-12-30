from __future__ import annotations

import pytest

from app.auth.middleware import AuthContextMiddleware, RequestIdMiddleware
from app.main import create_app

pytestmark = pytest.mark.unit


def test_middleware_order_and_routes() -> None:
    app = create_app()

    # user_middleware[0] is the outermost layer: RequestId must run before Auth
    assert [m.cls for m in app.user_middleware] == [RequestIdMiddleware, AuthContextMiddleware]

    paths = set(app.openapi()["paths"])
    assert {
        "/healthz",
        "/readyz",
        "/api/v1/documents",
        "/api/v1/documents/{document_id}",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs/{job_id}/replay",
    } <= paths
