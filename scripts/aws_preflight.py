"""Production preflight checks for AWS deployment (EC2 + RDS + ElastiCache + S3)."""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Status = Literal["PASS", "WARN", "FAIL", "INFO"]

ALLOWED_EMBEDDING_DIMS = frozenset({384, 768, 1024, 1536})
MIN_PGVECTOR_VERSION = (0, 8, 0)
DEFAULT_RECOMMENDED_PGVECTOR = "0.8.7"
MIN_SECRET_LEN = 32


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    message: str


@dataclass(frozen=True)
class PostgresProbeResult:
    pgvector_version: str | None
    chunks_embedding_dim: int | None


@dataclass(frozen=True)
class RedisProbeResult:
    ping_ok: bool
    maxmemory_policy: str | None


DbProbe = Callable[[str], PostgresProbeResult]
S3Probe = Callable[[str, str, str, bytes], bytes]
RedisProbe = Callable[[str], RedisProbeResult]
ModelExistsProbe = Callable[[str, Path | None], bool]


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a dotenv file into a dictionary without mutating os.environ."""
    env: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if val and val[0] in {"'", '"'} and val.find(val[0], 1) != -1:
            val = val[1 : val.find(val[0], 1)]
        else:
            val = re.sub(r"\s+#.*$", "", val).strip()
        env[key] = val
    return env


def _parse_semver(version: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", version)
    if not parts:
        return (0,)
    return tuple(int(p) for p in parts[:3])


def _default_db_probe(dsn: str) -> PostgresProbeResult:
    import psycopg

    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            row = cur.fetchone()
            pgvector_version: str | None = str(row[0]) if row else None
            if pgvector_version is None:
                cur.execute(
                    "SELECT default_version FROM pg_available_extensions WHERE name = 'vector'"
                )
                avail = cur.fetchone()
                if avail and avail[0]:
                    pgvector_version = str(avail[0])

            cur.execute("SELECT to_regclass('public.chunks')")
            table_row = cur.fetchone()
            chunks_dim: int | None = None
            if table_row and table_row[0] is not None:
                cur.execute(
                    "SELECT atttypmod FROM pg_attribute "
                    "WHERE attrelid = 'public.chunks'::regclass "
                    "AND attname = 'embedding' AND NOT attisdropped"
                )
                dim_row = cur.fetchone()
                if dim_row and dim_row[0] is not None and int(dim_row[0]) > 0:
                    chunks_dim = int(dim_row[0])

    return PostgresProbeResult(
        pgvector_version=pgvector_version,
        chunks_embedding_dim=chunks_dim,
    )


def _default_s3_probe(bucket: str, region: str, key: str, payload: bytes) -> bytes:
    import boto3

    client = boto3.client("s3", region_name=region)
    client.put_object(Bucket=bucket, Key=key, Body=payload)
    try:
        resp = client.get_object(Bucket=bucket, Key=key)
        return bytes(resp["Body"].read())
    finally:
        client.delete_object(Bucket=bucket, Key=key)


def _default_redis_probe(url: str) -> RedisProbeResult:
    import redis

    client = redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5)
    try:
        ping_ok = bool(client.ping())
        policy: str | None = None
        try:
            cfg = client.config_get("maxmemory-policy")
            if isinstance(cfg, dict) and "maxmemory-policy" in cfg:
                policy = str(cfg["maxmemory-policy"])
        except redis.RedisError:
            policy = None
        return RedisProbeResult(ping_ok=ping_ok, maxmemory_policy=policy)
    finally:
        client.close()


def _default_model_exists(model_id: str, hf_home: Path | None) -> bool:
    local_path = Path(model_id)
    if local_path.is_dir():
        return any(local_path.iterdir())
    base = hf_home if hf_home is not None else Path.home() / ".cache" / "huggingface"
    cache_dir_name = "models--" + model_id.replace("/", "--")
    snapshots_dir = base / "hub" / cache_dir_name / "snapshots"
    return snapshots_dir.is_dir() and any(snapshots_dir.iterdir())


def check_env(env: Mapping[str, str]) -> list[CheckResult]:
    results: list[CheckResult] = []

    app_env = env.get("APP_ENV", "")
    if app_env == "prod":
        results.append(CheckResult("env.app_env", "PASS", "APP_ENV=prod"))
    else:
        results.append(
            CheckResult("env.app_env", "FAIL", f"APP_ENV must be 'prod', got {app_env!r}")
        )

    for secret_key in ("JWT_SECRET", "API_KEY_HMAC_SECRET"):
        val = env.get(secret_key, "")
        if len(val) < MIN_SECRET_LEN:
            results.append(
                CheckResult(
                    f"env.{secret_key.lower()}",
                    "FAIL",
                    f"{secret_key} must be at least {MIN_SECRET_LEN} characters (got {len(val)})",
                )
            )
        else:
            results.append(
                CheckResult(f"env.{secret_key.lower()}", "PASS", f"{secret_key} length >= 32")
            )

    s3_endpoint = env.get("S3_ENDPOINT_URL", "").strip()
    if s3_endpoint:
        results.append(
            CheckResult(
                "env.s3_endpoint_url",
                "FAIL",
                f"S3_ENDPOINT_URL must be empty in prod (got {s3_endpoint!r})",
            )
        )
    else:
        results.append(
            CheckResult("env.s3_endpoint_url", "PASS", "S3_ENDPOINT_URL is unset (IAM role chain)")
        )

    strict_msgpack = env.get("LANGGRAPH_STRICT_MSGPACK", "").strip().lower()
    if strict_msgpack == "true":
        results.append(
            CheckResult("env.langgraph_strict_msgpack", "PASS", "LANGGRAPH_STRICT_MSGPACK=true")
        )
    else:
        results.append(
            CheckResult(
                "env.langgraph_strict_msgpack",
                "FAIL",
                "LANGGRAPH_STRICT_MSGPACK must be 'true' in prod",
            )
        )

    sync_url = env.get("DATABASE_URL_SYNC", "")
    if "sslmode=require" in sync_url:
        results.append(
            CheckResult(
                "env.database_url_sync",
                "PASS",
                "DATABASE_URL_SYNC includes sslmode=require",
            )
        )
    else:
        results.append(
            CheckResult(
                "env.database_url_sync",
                "FAIL",
                "DATABASE_URL_SYNC must include sslmode=require",
            )
        )

    async_url = env.get("DATABASE_URL_ASYNC", "")
    if "ssl=require" in async_url:
        results.append(
            CheckResult("env.database_url_async", "PASS", "DATABASE_URL_ASYNC includes ssl=require")
        )
    else:
        results.append(
            CheckResult(
                "env.database_url_async",
                "FAIL",
                "DATABASE_URL_ASYNC must include ssl=require",
            )
        )

    for required_var in ("S3_BUCKET", "REDIS_BROKER_URL", "REDIS_CACHE_URL"):
        if env.get(required_var, "").strip():
            results.append(
                CheckResult(f"env.{required_var.lower()}", "PASS", f"{required_var} set")
            )
        else:
            results.append(
                CheckResult(f"env.{required_var.lower()}", "FAIL", f"{required_var} is required")
            )

    raw_dim = env.get("EMBEDDING_DIM", "384").strip()
    try:
        dim = int(raw_dim)
    except ValueError:
        results.append(
            CheckResult(
                "env.embedding_dim",
                "FAIL",
                f"EMBEDDING_DIM must be an int, got {raw_dim!r}",
            )
        )
    else:
        if dim in ALLOWED_EMBEDDING_DIMS:
            results.append(CheckResult("env.embedding_dim", "PASS", f"EMBEDDING_DIM={dim}"))
        else:
            results.append(
                CheckResult(
                    "env.embedding_dim",
                    "FAIL",
                    f"EMBEDDING_DIM={dim} not in {sorted(ALLOWED_EMBEDDING_DIMS)}",
                )
            )

    return results


def check_postgres(
    env: Mapping[str, str],
    db_probe: DbProbe | None = None,
) -> list[CheckResult]:
    dsn = env.get("DATABASE_URL_SYNC", "").strip()
    if not dsn:
        return [CheckResult("postgres.connect", "FAIL", "DATABASE_URL_SYNC is not set")]

    probe = db_probe or _default_db_probe
    # psycopg.connect expects postgresql:// rather than SQLAlchemy's postgresql+psycopg://
    psycopg_dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        info = probe(psycopg_dsn)
    except Exception as exc:  # noqa: BLE001
        return [CheckResult("postgres.connect", "FAIL", f"Postgres connection failed: {exc}")]

    results: list[CheckResult] = [
        CheckResult("postgres.connect", "PASS", "Connected to Postgres"),
    ]

    recommended = env.get("PGVECTOR_RECOMMENDED_VERSION", DEFAULT_RECOMMENDED_PGVECTOR).strip()
    if info.pgvector_version is None:
        results.append(
            CheckResult(
                "postgres.pgvector",
                "FAIL",
                "pgvector extension is not installed/available",
            )
        )
    else:
        ver_tuple = _parse_semver(info.pgvector_version)
        rec_tuple = _parse_semver(recommended)
        if ver_tuple < MIN_PGVECTOR_VERSION:
            results.append(
                CheckResult(
                    "postgres.pgvector",
                    "FAIL",
                    f"pgvector {info.pgvector_version} < required floor 0.8.0",
                )
            )
        elif ver_tuple < rec_tuple:
            results.append(
                CheckResult(
                    "postgres.pgvector",
                    "WARN",
                    f"pgvector {info.pgvector_version} >= 0.8.0 "
                    f"but below recommended {recommended}",
                )
            )
        else:
            results.append(
                CheckResult("postgres.pgvector", "PASS", f"pgvector {info.pgvector_version}")
            )

    try:
        expected_dim = int(env.get("EMBEDDING_DIM", "384"))
    except ValueError:
        expected_dim = 384

    if info.chunks_embedding_dim is None:
        results.append(
            CheckResult(
                "postgres.embedding_dim",
                "INFO",
                "chunks table not migrated yet; skipping EMBEDDING_DIM column check",
            )
        )
    elif info.chunks_embedding_dim != expected_dim:
        results.append(
            CheckResult(
                "postgres.embedding_dim",
                "FAIL",
                f"chunks.embedding dim ({info.chunks_embedding_dim}) "
                f"!= EMBEDDING_DIM ({expected_dim})",
            )
        )
    else:
        results.append(
            CheckResult(
                "postgres.embedding_dim",
                "PASS",
                f"chunks.embedding dim matches EMBEDDING_DIM={expected_dim}",
            )
        )

    return results


def check_s3(
    env: Mapping[str, str],
    s3_probe: S3Probe | None = None,
) -> list[CheckResult]:
    bucket = env.get("S3_BUCKET", "").strip()
    region = env.get("S3_REGION", "us-east-1").strip() or "us-east-1"
    if not bucket:
        return [CheckResult("s3.probe", "FAIL", "S3_BUCKET is not set")]

    probe = s3_probe or _default_s3_probe
    key = f"_preflight/{uuid.uuid4()}"
    payload = b"rag-platform-preflight-probe"
    try:
        got = probe(bucket, region, key, payload)
    except Exception as exc:  # noqa: BLE001
        return [CheckResult("s3.probe", "FAIL", f"S3 put/get/delete probe failed: {exc}")]

    if got != payload:
        return [
            CheckResult("s3.probe", "FAIL", "S3 probe payload mismatch after get_object"),
        ]
    return [
        CheckResult("s3.probe", "PASS", f"S3 put/get/delete succeeded on s3://{bucket}/{key}"),
    ]


def check_redis(
    env: Mapping[str, str],
    redis_probe: RedisProbe | None = None,
) -> list[CheckResult]:
    probe = redis_probe or _default_redis_probe
    results: list[CheckResult] = []

    broker_url = env.get("REDIS_BROKER_URL", "").strip()
    if not broker_url:
        results.append(CheckResult("redis.broker", "FAIL", "REDIS_BROKER_URL is not set"))
    else:
        try:
            broker = probe(broker_url)
        except Exception as exc:  # noqa: BLE001
            results.append(CheckResult("redis.broker", "FAIL", f"Broker PING failed: {exc}"))
        else:
            if not broker.ping_ok:
                results.append(CheckResult("redis.broker", "FAIL", "Broker PING returned false"))
            elif broker.maxmemory_policy is None:
                results.append(
                    CheckResult(
                        "redis.broker",
                        "WARN",
                        "Broker PING ok; could not read maxmemory-policy (verify noeviction)",
                    )
                )
            elif broker.maxmemory_policy != "noeviction":
                results.append(
                    CheckResult(
                        "redis.broker",
                        "WARN",
                        f"Broker maxmemory-policy is {broker.maxmemory_policy!r}; "
                        "recommend 'noeviction' to prevent Celery task loss",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        "redis.broker",
                        "PASS",
                        "Broker PING ok (maxmemory-policy=noeviction)",
                    )
                )

    cache_url = env.get("REDIS_CACHE_URL", "").strip()
    if not cache_url:
        results.append(CheckResult("redis.cache", "FAIL", "REDIS_CACHE_URL is not set"))
    else:
        try:
            cache = probe(cache_url)
        except Exception as exc:  # noqa: BLE001
            results.append(CheckResult("redis.cache", "FAIL", f"Cache PING failed: {exc}"))
        else:
            if not cache.ping_ok:
                results.append(CheckResult("redis.cache", "FAIL", "Cache PING returned false"))
            elif cache.maxmemory_policy is None:
                results.append(
                    CheckResult(
                        "redis.cache",
                        "WARN",
                        "Cache PING ok; could not read maxmemory-policy (recommend volatile-lru)",
                    )
                )
            elif cache.maxmemory_policy == "allkeys-lru":
                results.append(
                    CheckResult(
                        "redis.cache",
                        "WARN",
                        "Cache uses 'allkeys-lru'; rag:{tenant}:ver has no TTL and may be evicted "
                        "(recommend 'volatile-lru')",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        "redis.cache",
                        "PASS",
                        f"Cache PING ok (maxmemory-policy={cache.maxmemory_policy})",
                    )
                )

    return results


def check_models(
    env: Mapping[str, str],
    model_exists: ModelExistsProbe | None = None,
) -> list[CheckResult]:
    exists_fn = model_exists or _default_model_exists
    hf_home_raw = env.get("HF_HOME") or os.environ.get("HF_HOME", "")
    hf_home = Path(hf_home_raw) if hf_home_raw.strip() else None

    results: list[CheckResult] = []
    emb_provider = env.get("EMBEDDING_PROVIDER", "local").strip() or "local"
    emb_model = env.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5").strip()
    if emb_provider == "local":
        if exists_fn(emb_model, hf_home):
            results.append(
                CheckResult("models.embedding", "PASS", f"Local weights present for {emb_model}")
            )
        else:
            results.append(
                CheckResult(
                    "models.embedding",
                    "FAIL",
                    f"Missing local weights for {emb_model}; run python scripts/download_models.py",
                )
            )
    else:
        results.append(
            CheckResult(
                "models.embedding",
                "INFO",
                f"EMBEDDING_PROVIDER={emb_provider}; local weights not required",
            )
        )

    rerank_provider = env.get("RERANKER_PROVIDER", "cross_encoder").strip() or "cross_encoder"
    rerank_model = env.get("RERANKER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2").strip()
    if rerank_provider == "cross_encoder":
        if exists_fn(rerank_model, hf_home):
            results.append(
                CheckResult("models.reranker", "PASS", f"Local weights present for {rerank_model}")
            )
        else:
            results.append(
                CheckResult(
                    "models.reranker",
                    "FAIL",
                    f"Missing local weights for {rerank_model}; "
                    "run python scripts/download_models.py",
                )
            )
    else:
        results.append(
            CheckResult(
                "models.reranker",
                "INFO",
                f"RERANKER_PROVIDER={rerank_provider}; local weights not required",
            )
        )

    return results


def run_preflight(
    env: Mapping[str, str],
    *,
    db_probe: DbProbe | None = None,
    s3_probe: S3Probe | None = None,
    redis_probe: RedisProbe | None = None,
    model_exists: ModelExistsProbe | None = None,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    results.extend(check_env(env))
    results.extend(check_postgres(env, db_probe=db_probe))
    results.extend(check_s3(env, s3_probe=s3_probe))
    results.extend(check_redis(env, redis_probe=redis_probe))
    results.extend(check_models(env, model_exists=model_exists))
    return results


def has_failures(results: list[CheckResult]) -> bool:
    return any(r.status == "FAIL" for r in results)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run AWS production preflight checks.")
    parser.add_argument(
        "--env-file",
        default=".env.prod",
        help="Path to rendered production env file (default: .env.prod)",
    )
    args = parser.parse_args(argv)

    env_path = Path(args.env_file)
    if not env_path.is_file():
        print(f"[FAIL] env_file: {env_path} does not exist", file=sys.stderr)
        return 1

    env = parse_env_file(env_path)
    results = run_preflight(env)

    for res in results:
        print(f"[{res.status}] {res.name}: {res.message}")

    fails = sum(1 for r in results if r.status == "FAIL")
    warns = sum(1 for r in results if r.status == "WARN")
    print(f"\nSummary: {len(results)} checks, {fails} failed, {warns} warnings.")
    return 1 if fails > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
