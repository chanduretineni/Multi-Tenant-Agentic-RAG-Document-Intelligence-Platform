from __future__ import annotations

from pathlib import Path

import pytest

from scripts.aws_preflight import (
    PostgresProbeResult,
    RedisProbeResult,
    check_env,
    check_models,
    check_postgres,
    check_redis,
    check_s3,
    has_failures,
    main,
    parse_env_file,
    run_preflight,
)


def _valid_prod_env() -> dict[str, str]:
    return {
        "APP_ENV": "prod",
        "JWT_SECRET": "a" * 32,
        "API_KEY_HMAC_SECRET": "b" * 32,
        "S3_ENDPOINT_URL": "",
        "S3_BUCKET": "rag-prod-docs",
        "S3_REGION": "us-east-1",
        "LANGGRAPH_STRICT_MSGPACK": "true",
        "DATABASE_URL_SYNC": "postgresql+psycopg://u:p@rds:5432/rag?sslmode=require",
        "DATABASE_URL_ASYNC": "postgresql+asyncpg://u:p@rds:5432/rag?ssl=require",
        "REDIS_BROKER_URL": "redis://broker:6379/0",
        "REDIS_CACHE_URL": "redis://cache:6379/1",
        "EMBEDDING_DIM": "384",
        "EMBEDDING_PROVIDER": "local",
        "EMBEDDING_MODEL": "BAAI/bge-small-en-v1.5",
        "RERANKER_PROVIDER": "cross_encoder",
        "RERANKER_MODEL": "cross-encoder/ms-marco-MiniLM-L-6-v2",
        "PGVECTOR_RECOMMENDED_VERSION": "0.8.7",
    }


def _statuses(results: list) -> dict[str, str]:
    return {r.name: r.status for r in results}


def test_parse_env_file_does_not_mutate_os_environ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PREFLIGHT_ONLY_VAR", raising=False)
    env_file = tmp_path / ".env.prod"
    env_file.write_text(
        "# comment\n"
        "export APP_ENV=prod\n"
        'JWT_SECRET="secret-value" # inline comment\n'
        "S3_ENDPOINT_URL=\n"
        "PREFLIGHT_ONLY_VAR=hello\n",
        encoding="utf-8",
    )
    parsed = parse_env_file(env_file)
    assert parsed["APP_ENV"] == "prod"
    assert parsed["JWT_SECRET"] == "secret-value"  # noqa: S105
    assert parsed["S3_ENDPOINT_URL"] == ""
    assert parsed["PREFLIGHT_ONLY_VAR"] == "hello"
    import os

    assert "PREFLIGHT_ONLY_VAR" not in os.environ


def test_check_env_happy_path() -> None:
    results = check_env(_valid_prod_env())
    assert not has_failures(results)
    assert all(r.status == "PASS" for r in results)


def test_check_env_failures() -> None:
    env = _valid_prod_env()
    env["APP_ENV"] = "local"
    env["JWT_SECRET"] = "too-short"  # noqa: S105
    env["API_KEY_HMAC_SECRET"] = "short"  # noqa: S105
    env["S3_ENDPOINT_URL"] = "http://localhost:9000"
    env["LANGGRAPH_STRICT_MSGPACK"] = "false"
    env["DATABASE_URL_SYNC"] = "postgresql+psycopg://u:p@rds:5432/rag"
    env["DATABASE_URL_ASYNC"] = "postgresql+asyncpg://u:p@rds:5432/rag"
    env["EMBEDDING_DIM"] = "999"

    statuses = _statuses(check_env(env))
    assert statuses["env.app_env"] == "FAIL"
    assert statuses["env.jwt_secret"] == "FAIL"  # noqa: S105
    assert statuses["env.api_key_hmac_secret"] == "FAIL"  # noqa: S105
    assert statuses["env.s3_endpoint_url"] == "FAIL"
    assert statuses["env.langgraph_strict_msgpack"] == "FAIL"
    assert statuses["env.database_url_sync"] == "FAIL"
    assert statuses["env.database_url_async"] == "FAIL"
    assert statuses["env.embedding_dim"] == "FAIL"


def test_check_postgres_pgvector_floor_and_warn() -> None:
    env = _valid_prod_env()

    fail_res = _statuses(check_postgres(env, db_probe=lambda _: PostgresProbeResult("0.7.4", 384)))
    assert fail_res["postgres.pgvector"] == "FAIL"
    assert fail_res["postgres.embedding_dim"] == "PASS"

    warn_res = _statuses(check_postgres(env, db_probe=lambda _: PostgresProbeResult("0.8.2", 384)))
    assert warn_res["postgres.pgvector"] == "WARN"

    pass_res = _statuses(check_postgres(env, db_probe=lambda _: PostgresProbeResult("0.8.7", 384)))
    assert pass_res["postgres.pgvector"] == "PASS"

    missing_res = _statuses(check_postgres(env, db_probe=lambda _: PostgresProbeResult(None, None)))
    assert missing_res["postgres.pgvector"] == "FAIL"
    assert missing_res["postgres.embedding_dim"] == "INFO"


def test_check_postgres_dim_mismatch_and_connect_error() -> None:
    env = _valid_prod_env()

    mismatch = _statuses(check_postgres(env, db_probe=lambda _: PostgresProbeResult("0.8.7", 1536)))
    assert mismatch["postgres.embedding_dim"] == "FAIL"

    def _boom(_: str) -> PostgresProbeResult:
        raise RuntimeError("timeout")

    conn_err = _statuses(check_postgres(env, db_probe=_boom))
    assert conn_err["postgres.connect"] == "FAIL"


def test_check_s3_pass_mismatch_and_error() -> None:
    env = _valid_prod_env()

    ok = _statuses(check_s3(env, s3_probe=lambda _b, _r, _k, payload: payload))
    assert ok["s3.probe"] == "PASS"

    bad_bytes = _statuses(check_s3(env, s3_probe=lambda _b, _r, _k, _p: b"corrupt"))
    assert bad_bytes["s3.probe"] == "FAIL"

    def _s3_err(_b: str, _r: str, _k: str, _p: bytes) -> bytes:
        raise PermissionError("AccessDenied")

    err = _statuses(check_s3(env, s3_probe=_s3_err))
    assert err["s3.probe"] == "FAIL"


def test_check_redis_policies_and_errors() -> None:
    env = _valid_prod_env()

    def _good(url: str) -> RedisProbeResult:
        if url.endswith("/0"):
            return RedisProbeResult(True, "noeviction")
        return RedisProbeResult(True, "volatile-lru")

    ok = _statuses(check_redis(env, redis_probe=_good))
    assert ok["redis.broker"] == "PASS"
    assert ok["redis.cache"] == "PASS"

    def _bad_policies(url: str) -> RedisProbeResult:
        if url.endswith("/0"):
            return RedisProbeResult(True, "volatile-lru")
        return RedisProbeResult(True, "allkeys-lru")

    warns = _statuses(check_redis(env, redis_probe=_bad_policies))
    assert warns["redis.broker"] == "WARN"
    assert warns["redis.cache"] == "WARN"

    def _down(_: str) -> RedisProbeResult:
        raise ConnectionError("refused")

    errs = _statuses(check_redis(env, redis_probe=_down))
    assert errs["redis.broker"] == "FAIL"
    assert errs["redis.cache"] == "FAIL"


def test_check_models_present_missing_and_remote() -> None:
    env = _valid_prod_env()

    present = _statuses(check_models(env, model_exists=lambda _m, _h: True))
    assert present["models.embedding"] == "PASS"
    assert present["models.reranker"] == "PASS"

    missing = _statuses(check_models(env, model_exists=lambda _m, _h: False))
    assert missing["models.embedding"] == "FAIL"
    assert missing["models.reranker"] == "FAIL"

    remote_env = _valid_prod_env()
    remote_env["EMBEDDING_PROVIDER"] = "openai"
    remote_env["RERANKER_PROVIDER"] = "cohere"
    remote = _statuses(check_models(remote_env, model_exists=lambda _m, _h: False))
    assert remote["models.embedding"] == "INFO"
    assert remote["models.reranker"] == "INFO"


def test_run_preflight_happy_path_and_cli(tmp_path: Path) -> None:
    env = _valid_prod_env()
    results = run_preflight(
        env,
        db_probe=lambda _: PostgresProbeResult("0.8.7", 384),
        s3_probe=lambda _b, _r, _k, p: p,
        redis_probe=lambda u: RedisProbeResult(
            True, "noeviction" if u.endswith("/0") else "volatile-lru"
        ),
        model_exists=lambda _m, _h: True,
    )
    assert not has_failures(results)
    assert all(r.status == "PASS" for r in results)

    # Missing env file returns exit code 1
    assert main(["--env-file", str(tmp_path / "missing.env")]) == 1
