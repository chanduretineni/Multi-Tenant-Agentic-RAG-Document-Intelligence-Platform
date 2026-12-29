from __future__ import annotations

import os

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_default_settings():
    settings = Settings()
    assert settings.APP_ENV == "local"
    assert settings.LANGGRAPH_STRICT_MSGPACK is True
    assert settings.EMBEDDING_DIM == 384
    assert "hr_admin" in settings.UPLOAD_ROLES
    assert "legal" in settings.UPLOAD_ROLES


def test_short_jwt_secret_rejected():
    with pytest.raises(ValidationError, match="JWT_SECRET must be at least 32 characters long"):
        Settings(JWT_SECRET="short-secret")  # noqa: S106


def test_short_api_key_hmac_secret_rejected():
    with pytest.raises(
        ValidationError, match="API_KEY_HMAC_SECRET must be at least 32 characters long"
    ):
        Settings(API_KEY_HMAC_SECRET="too-short")  # noqa: S106


def test_role_parsing_from_string():
    settings = Settings(UPLOAD_ROLES="admin, reviewer , auditor")
    assert settings.UPLOAD_ROLES == frozenset({"admin", "reviewer", "auditor"})


def test_invalid_embedding_dim_rejected():
    with pytest.raises(ValidationError, match="EMBEDDING_DIM must be one of"):
        Settings(EMBEDDING_DIM=512)


def test_langgraph_strict_msgpack_prod_enforcement():
    # Prod with False must be rejected
    with pytest.raises(
        ValidationError, match="LANGGRAPH_STRICT_MSGPACK must be true when APP_ENV == 'prod'"
    ):
        Settings(APP_ENV="prod", LANGGRAPH_STRICT_MSGPACK=False)

    # Prod with True is accepted
    prod_settings = Settings(APP_ENV="prod", LANGGRAPH_STRICT_MSGPACK=True)
    assert prod_settings.LANGGRAPH_STRICT_MSGPACK is True


def test_get_settings_exports_msgpack_env():
    get_settings.cache_clear()
    settings = get_settings()
    assert os.environ.get("LANGGRAPH_STRICT_MSGPACK") == "true"
    assert settings.LANGGRAPH_STRICT_MSGPACK is True
