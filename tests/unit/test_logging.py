from __future__ import annotations

import io
import json
import logging

import pytest
import structlog

from app.config import Settings
from app.logging_config import bind_request_context, clear_request_context, configure_logging

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reset_logging():
    clear_request_context()
    yield
    clear_request_context()


def test_json_logging_with_bound_contextvars():
    stream = io.StringIO()
    settings = Settings(LOG_JSON=True, LOG_LEVEL="DEBUG")

    configure_logging(settings)

    # Re-route root logger stream handler to our buffer
    root = logging.getLogger()
    for h in root.handlers:
        if isinstance(h, logging.StreamHandler):
            h.stream = stream

    bind_request_context(request_id="req-123", tenant_id="acme_corp", sub="alice")

    logger = structlog.get_logger("test_logger")
    logger.info("user_authenticated", action="login")

    output = stream.getvalue().strip()
    assert output, "Expected JSON log line"

    log_data = json.loads(output)
    assert log_data["event"] == "user_authenticated"
    assert log_data["level"] == "info"
    assert log_data["request_id"] == "req-123"
    assert log_data["tenant_id"] == "acme_corp"
    assert log_data["sub"] == "alice"
    assert log_data["action"] == "login"
    assert "timestamp" in log_data
