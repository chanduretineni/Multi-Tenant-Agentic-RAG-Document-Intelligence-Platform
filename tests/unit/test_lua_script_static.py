from __future__ import annotations

import re
from pathlib import Path

LUA = Path(__file__).resolve().parents[2] / "app" / "cache" / "lua" / "token_bucket.lua"


def _code() -> str:
    return "\n".join(
        line for line in LUA.read_text(encoding="utf-8").splitlines() if not line.startswith("--")
    )


def test_script_uses_server_side_time() -> None:
    assert "redis.call('TIME')" in _code()


def test_script_never_uses_client_clock() -> None:
    assert not re.search(r"\bos\.time\b", _code())


def test_script_uses_expected_redis_commands() -> None:
    code = _code()
    for command in ("HMGET", "HSET", "PEXPIRE"):
        assert f"redis.call('{command}'" in code
