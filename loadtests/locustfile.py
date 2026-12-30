"""Locust suite for the RAG platform.

``LOADTEST_MODE=mock`` (default): SearchUser / ChatUser / ListUser against the mock-provider stack
(``docker-compose.loadtest.yml``). ``LOADTEST_MODE=live``: ChatUser only, for real TTFT / streaming
concurrency against a live LLM. Upload and rate-limit probes are opt-in via ``--tags upload`` /
``--tags ratelimit``.
"""

from __future__ import annotations

import os
import random
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import requests
from locust import HttpUser, between, events, tag, task

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.auth.jwt_auth import issue_jwt  # noqa: E402
from app.config import get_settings  # noqa: E402
from loadtests.helpers import SSEParser, ZipfQuerySampler, make_query  # noqa: E402

LIVE = os.environ.get("LOADTEST_MODE", "mock").strip().lower() == "live"
POOL_SIZE = int(os.environ.get("LOADTEST_QUERY_POOL_SIZE", "50"))
SEED = int(os.environ.get("LOADTEST_SEED", "42"))
TENANTS = [f"load_t{i:02d}" for i in range(1, 21)] + ["acme_corp"]
SEARCH_MODES = ("hybrid", "hybrid_rerank")

_SAMPLER = ZipfQuerySampler(POOL_SIZE, SEED)
_SPEND_USD = [0.0]


def _tags_from_argv() -> set[str]:
    """Tags passed on the Locust CLI (needed because weight-0 users are never spawned)."""
    argv = sys.argv
    tags: set[str] = set()
    for i, arg in enumerate(argv):
        if arg.startswith("--tags="):
            tags.update(arg.split("=", 1)[1].split(","))
        elif arg in ("--tags", "-T"):
            for value in argv[i + 1 :]:
                if value.startswith("-"):
                    break
                tags.add(value)
    return tags


_CLI_TAGS = _tags_from_argv()
_SPECIAL = _CLI_TAGS & {"upload", "ratelimit"}


def _weight(default: int, special_tag: str | None = None) -> int:
    """Weight for a user class: only the tagged probe runs when ``upload``/``ratelimit`` is set."""
    if special_tag is not None:
        return 1 if special_tag in _SPECIAL else 0
    if _SPECIAL:
        return 0
    return default


def _record_cache(environment: Any, hit: bool) -> None:
    # Logged directly on its own stats entry so it is reported in the CSV but does not inflate
    # the Aggregated row (events.request would add it to ``stats.total``).
    environment.stats.get("cache_hit" if hit else "cache_miss", "CACHE").log(0, 0)


class _TenantUser(HttpUser):
    abstract = True
    wait_time = between(0.1, 0.5)
    roles: list[str] = ["employee"]  # noqa: RUF012

    def _tenant(self) -> str:
        return random.choice(TENANTS)  # noqa: S311

    def on_start(self) -> None:
        self.tenant_id = self._tenant()
        token = issue_jwt(
            sub=f"loadtest-{uuid.uuid4().hex[:8]}",
            tenant_id=self.tenant_id,
            roles=self.roles,
            ttl_minutes=240,
            settings=get_settings(),
        )
        self.headers = {"Authorization": f"Bearer {token}"}


class SearchUser(_TenantUser):
    weight = 0 if LIVE else _weight(6)

    @tag("search")
    @task
    def search(self) -> None:
        mode = random.choice(SEARCH_MODES)  # noqa: S311
        body = {"query": _SAMPLER.sample_query(), "mode": mode, "top_k": 5}
        with self.client.post(
            "/api/v1/retrieval/search",
            json=body,
            headers=self.headers,
            name=f"search_{mode}",
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            try:
                hit = bool(resp.json().get("cache_hit", False))
            except ValueError:
                resp.failure("invalid JSON")
                return
            resp.success()
        _record_cache(self.environment, hit)


class ChatUser(_TenantUser):
    weight = 1 if LIVE else _weight(2)

    def on_start(self) -> None:
        super().on_start()
        self._http = requests.Session()

    @tag("chat")
    @task
    def chat(self) -> None:
        message = f"What is the {make_query(random.randrange(POOL_SIZE))}?"  # noqa: S311
        start = time.perf_counter()
        parser = SSEParser(start)
        failure: Exception | None = None
        try:
            with self._http.post(
                f"{self.host}/api/v1/chat/stream",
                json={"message": message},
                headers=self.headers,
                stream=True,
                timeout=120,
            ) as resp:
                if resp.status_code != 200:
                    failure = RuntimeError(f"HTTP {resp.status_code}")
                else:
                    resp.encoding = "utf-8"
                    for line in resp.iter_lines(chunk_size=1024, decode_unicode=True):
                        parser.feed_line(line.decode() if isinstance(line, bytes) else line)
                    parser.finish()
        except requests.RequestException as exc:
            failure = exc
        if failure is None and parser.error is not None:
            failure = RuntimeError(f"SSE error: {parser.error}")
        elif failure is None and not parser.done:
            failure = RuntimeError("stream ended without done event")

        total_ms = (time.perf_counter() - start) * 1000.0
        if parser.usd_cost is not None:
            _SPEND_USD[0] += parser.usd_cost
        fire = self.environment.events.request.fire
        if parser.ttft_ms is not None:
            fire(
                request_type="SSE",
                name="chat_ttft",
                response_time=parser.ttft_ms,
                response_length=0,
                exception=None,
            )
        fire(
            request_type="SSE",
            name="chat_total",
            response_time=parser.total_ms if parser.total_ms is not None else total_ms,
            response_length=0,
            exception=failure,
        )


class ListUser(_TenantUser):
    weight = 0 if LIVE else _weight(1)

    @tag("list")
    @task
    def list_documents(self) -> None:
        self.client.get("/api/v1/documents", headers=self.headers, name="list_documents")


class UploadUser(_TenantUser):
    weight = 0 if LIVE else _weight(0, "upload")
    roles = ["hr_admin"]  # noqa: RUF012

    @tag("upload")
    @task
    def upload(self) -> None:
        uid = uuid.uuid4().hex
        content = f"# Load test {uid}\n\nSynthetic retention policy note {uid}.\n"
        self.client.post(
            "/api/v1/documents",
            headers=self.headers,
            files={"file": (f"load-{uid}.md", content.encode(), "text/markdown")},
            data={"allowed_roles": "employee", "title": f"Load test {uid[:8]}"},
            name="upload_document",
        )


class RateLimitProbeUser(_TenantUser):
    weight = 0 if LIVE else _weight(0, "ratelimit")
    wait_time = between(0, 0)

    def _tenant(self) -> str:
        return TENANTS[0]

    @tag("ratelimit")
    @task
    def probe(self) -> None:
        with self.client.post(
            "/api/v1/retrieval/search",
            json={"query": make_query(0), "mode": "hybrid", "top_k": 5, "use_cache": False},
            headers=self.headers,
            name="ratelimit_probe",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            elif resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    resp.success()
                else:
                    resp.failure(f"429 without integer Retry-After: {retry_after!r}")
            else:
                resp.failure(f"HTTP {resp.status_code}")


@events.quitting.add_listener
def _print_spend(environment: Any, **_kwargs: Any) -> None:
    if LIVE:
        print(f"Estimated total LLM spend (sum of final.metrics.usd_cost): ${_SPEND_USD[0]:.6f}")
