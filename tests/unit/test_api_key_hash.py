from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta
from typing import Any

import pytest

from app.auth import api_keys
from app.auth.api_keys import (
    generate_api_key,
    hash_api_key,
    parse_api_key_prefix,
    resolve_api_key,
)
from app.config import Settings
from app.core.errors import Unauthenticated

pytestmark = pytest.mark.unit

SETTINGS = Settings(API_KEY_HMAC_SECRET="h" * 40, _env_file=None)  # type: ignore[call-arg]


class _EmptyResult:
    def scalar_one_or_none(self) -> None:
        return None


class _SessionWithoutRows:
    async def execute(self, *_: Any, **__: Any) -> _EmptyResult:
        return _EmptyResult()


def test_hash_is_deterministic_hmac_sha256() -> None:
    expected = hmac.new(b"h" * 40, b"rk_abc", hashlib.sha256).digest()
    assert hash_api_key("rk_abc", "h" * 40) == expected
    assert hash_api_key("rk_abc", "h" * 40) == hash_api_key("rk_abc", "h" * 40)
    assert hash_api_key("rk_abd", "h" * 40) != expected
    assert hash_api_key("rk_abc", "g" * 40) != expected


def test_generated_key_format_and_hash() -> None:
    key = generate_api_key("acme_corp", "svc", ["employee"], timedelta(days=1), SETTINGS)
    assert len(key.plaintext) == 3 + 8 + 1 + 43
    assert key.plaintext.startswith("rk_")
    assert parse_api_key_prefix(key.plaintext) == key.key_prefix
    assert key.key_hash == hash_api_key(key.plaintext, SETTINGS.API_KEY_HMAC_SECRET)
    assert key.expires_at is not None
    assert generate_api_key("acme_corp", "svc", ["employee"], None, SETTINGS).expires_at is None


def test_wrong_key_does_not_match_stored_hash() -> None:
    key = generate_api_key("acme_corp", "svc", ["employee"], None, SETTINGS)
    other = generate_api_key("acme_corp", "svc", ["employee"], None, SETTINGS)
    assert not hmac.compare_digest(
        key.key_hash, hash_api_key(other.plaintext, SETTINGS.API_KEY_HMAC_SECRET)
    )


@pytest.mark.parametrize(
    "raw", ["", "rk_short_x", "xx_abcdefgh_" + "a" * 43, "rk_abcdefgh_" + "a" * 42]
)
def test_malformed_keys_have_no_prefix(raw: str) -> None:
    assert parse_api_key_prefix(raw) is None


def test_generate_rejects_invalid_roles() -> None:
    with pytest.raises(ValueError):
        generate_api_key("acme_corp", "svc", ["Bad-Role"], None, SETTINGS)
    with pytest.raises(ValueError):
        generate_api_key("acme_corp", "svc", [], None, SETTINGS)


@pytest.mark.parametrize("raw", ["rk_abcdefgh_" + "a" * 43, "garbage"])
async def test_unknown_or_malformed_prefix_still_does_a_dummy_compare(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(api_keys.hmac, "compare_digest", spy)
    with pytest.raises(Unauthenticated):
        await resolve_api_key(_SessionWithoutRows(), raw, SETTINGS)  # type: ignore[arg-type]
    assert len(calls) == 1
