"""Guided demo walkthrough: ingestion -> ACL isolation -> hybrid RAG stream -> HITL approval.

Usage:
    python scripts/seed_demo.py --mode mock            # asserts structure only for the RAG answer
    python scripts/seed_demo.py --mode live --fast     # also asserts the "90 days" value
    python scripts/seed_demo.py --only ingest-new-doc  # upload a unique Markdown note (cache drill)

Provisioning talks to the database directly (sync session, same helpers as create_api_key.py);
every step after that goes through the HTTP API at --base-url using X-API-Key credentials stored
in the gitignored `.demo_keys.json`. Exit code is non-zero if any step fails.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.auth.api_keys import hash_api_key, parse_api_key_prefix  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.models import ApiKey  # noqa: E402
from app.db.session_sync import get_sync_sessionmaker  # noqa: E402
from scripts.create_api_key import create_key, ensure_tenant  # noqa: E402

KEYS_FILE = REPO_ROOT / ".demo_keys.json"
MANIFEST_PATH = REPO_ROOT / "data" / "demo" / "manifest.json"

TENANTS = ("acme_corp", "globex_inc")
# (name, tenant_id, role)
DEMO_USERS: tuple[tuple[str, str, str], ...] = (
    ("alice", "acme_corp", "employee"),
    ("bob", "acme_corp", "legal"),
    ("carol", "acme_corp", "hr_admin"),
    ("dave", "globex_inc", "employee"),
    ("erin", "globex_inc", "legal"),
    ("frank", "globex_inc", "hr_admin"),
)
UPLOADERS = {"acme_corp": "carol", "globex_inc": "frank"}  # roles inside UPLOAD_ROLES

COMPENSATION_SLUG = "acme-compensation-and-disciplinary-policy"
MSA_SLUG = "acme-vendor-msa-northwind"
SEC_POLICY_SLUG = "acme-information-security-policy"
RAG_QUESTION = "What is the password rotation interval required by POL-SEC-014?"
TICKET_MESSAGE = "Please open a compliance ticket: contractors have no password policy documented"

RESET = "\033[0m"
_COLORS = {"cyan": "\033[36m", "green": "\033[32m", "red": "\033[31m", "yellow": "\033[33m"}
_COLOR_ON = False


class StepFailure(Exception):
    """An assertion of the walkthrough failed."""


@dataclass(frozen=True)
class DemoUser:
    name: str
    tenant_id: str
    roles: tuple[str, ...]
    api_key: str

    @property
    def headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key}


@dataclass
class DemoContext:
    client: httpx.AsyncClient
    users: dict[str, DemoUser]
    session_factory: sessionmaker[Session]
    mode: str = "mock"
    fast: bool = False
    poll_timeout_s: float = 300.0
    poll_interval_s: float = 1.0
    ticket_ids: list[str] = field(default_factory=list)
    thread_ids: list[str] = field(default_factory=list)

    async def pause(self, seconds: float = 1.0) -> None:
        if not self.fast:
            await asyncio.sleep(seconds)


@dataclass
class StepResult:
    name: str
    passed: bool
    elapsed_s: float
    detail: str = ""


# ---------------------------------------------------------------------------------------------
# console helpers
# ---------------------------------------------------------------------------------------------


def _enable_windows_vt() -> bool:
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def _detect_color() -> bool:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    return _enable_windows_vt() if sys.platform == "win32" else True


def paint(color: str, value: str) -> str:
    return f"{_COLORS[color]}{value}{RESET}" if _COLOR_ON else value


def header(title: str) -> None:
    line = "=" * 78
    print(f"\n{paint('cyan', line)}\n{paint('cyan', '== ' + title)}\n{paint('cyan', line)}")


def ok(message: str) -> None:
    print(f"  {paint('green', '[ok]')} {message}")


def info(message: str) -> None:
    print(f"  {paint('yellow', '-->')} {message}")


def check(condition: bool, message: str) -> None:
    if not condition:
        raise StepFailure(message)
    ok(message)


# ---------------------------------------------------------------------------------------------
# provisioning (direct DB, sync)
# ---------------------------------------------------------------------------------------------


def _load_keys(keys_file: Path) -> dict[str, Any]:
    if not keys_file.exists():
        return {}
    try:
        data = json.loads(keys_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _key_is_valid(session: Session, raw_key: str, name: str, tenant_id: str, role: str) -> bool:
    prefix = parse_api_key_prefix(raw_key)
    if prefix is None:
        return False
    row = session.execute(select(ApiKey).where(ApiKey.key_prefix == prefix)).scalar_one_or_none()
    if row is None:
        return False
    candidate = hash_api_key(raw_key, get_settings().API_KEY_HMAC_SECRET)
    if not hmac.compare_digest(row.key_hash, candidate):
        return False
    if row.revoked_at is not None:
        return False
    if row.expires_at is not None and row.expires_at <= datetime.now(UTC):
        return False
    return row.tenant_id == tenant_id and row.sub == name and list(row.roles) == [role]


def provision_users(
    session_factory: sessionmaker[Session], keys_file: Path = KEYS_FILE, reset: bool = False
) -> dict[str, DemoUser]:
    """Ensure tenants + the 6 demo users exist; reuse still-valid keys unless `reset`."""
    stored = _load_keys(keys_file)
    users: dict[str, DemoUser] = {}
    with session_factory() as session:
        for tenant_id in TENANTS:
            ensure_tenant(session, tenant_id)
        for name, tenant_id, role in DEMO_USERS:
            if reset:
                session.execute(
                    text(
                        "UPDATE api_keys SET revoked_at = now() "
                        "WHERE tenant_id = :t AND sub = :s AND revoked_at IS NULL"
                    ),
                    {"t": tenant_id, "s": name},
                )
            raw_key = None if reset else (stored.get(name) or {}).get("api_key")
            if not isinstance(raw_key, str) or not _key_is_valid(
                session, raw_key, name, tenant_id, role
            ):
                raw_key = create_key(session, tenant_id, name, [role])
            users[name] = DemoUser(name, tenant_id, (role,), raw_key)
        session.commit()
    keys_file.write_text(
        json.dumps(
            {
                u.name: {"tenant_id": u.tenant_id, "roles": list(u.roles), "api_key": u.api_key}
                for u in users.values()
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return users


# ---------------------------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------------------------


def load_manifest() -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return manifest


async def _call(
    ctx: DemoContext, method: str, url: str, user: DemoUser, **kwargs: Any
) -> httpx.Response:
    """One request as `user`; honours `Retry-After` on 429 (the tenant token bucket)."""
    resp = await ctx.client.request(method, url, headers=user.headers, **kwargs)
    for _ in range(5):
        if resp.status_code != 429:
            break
        await asyncio.sleep(min(float(resp.headers.get("Retry-After", "1")), 10.0))
        resp = await ctx.client.request(method, url, headers=user.headers, **kwargs)
    return resp


async def _upload(
    ctx: DemoContext,
    user: DemoUser,
    filename: str,
    data: bytes,
    content_type: str,
    allowed_roles: list[str],
    title: str,
) -> tuple[int, dict[str, Any]]:
    resp = await _call(
        ctx,
        "POST",
        "/api/v1/documents",
        user,
        files={"file": (filename, data, content_type)},
        data={"allowed_roles": ",".join(allowed_roles), "title": title},
    )
    if resp.status_code not in (200, 202):
        raise StepFailure(f"upload {filename} as {user.name}: HTTP {resp.status_code} {resp.text}")
    return resp.status_code, resp.json()


async def _wait_job(ctx: DemoContext, user: DemoUser, job_id: str, label: str) -> dict[str, Any]:
    deadline = time.monotonic() + ctx.poll_timeout_s
    while True:
        resp = await _call(ctx, "GET", f"/api/v1/jobs/{job_id}", user)
        if resp.status_code != 200:
            raise StepFailure(f"job {job_id} ({label}): HTTP {resp.status_code} {resp.text}")
        body: dict[str, Any] = resp.json()
        status = body["status"]
        if status == "COMPLETED":
            return body
        if status in ("DLQ", "FAILED"):
            raise StepFailure(f"job {job_id} ({label}) ended {status}: {body.get('last_error')}")
        if time.monotonic() > deadline:
            raise StepFailure(
                f"job {job_id} ({label}) still {status} after {ctx.poll_timeout_s:.0f}s "
                "- is the Celery worker running?"
            )
        await asyncio.sleep(ctx.poll_interval_s)


async def _search(
    ctx: DemoContext, user: DemoUser, query: str, top_k: int = 10
) -> tuple[dict[str, Any], str]:
    resp = await _call(
        ctx,
        "POST",
        "/api/v1/retrieval/search",
        user,
        json={"query": query, "mode": "hybrid_rerank", "top_k": top_k},
    )
    if resp.status_code != 200:
        raise StepFailure(f"search as {user.name}: HTTP {resp.status_code} {resp.text}")
    return resp.json(), resp.text


def _slugs_of(tenant_id: str) -> set[str]:
    return {d["slug"] for d in load_manifest()["documents"] if d["tenant_id"] == tenant_id}


def _scan_leak(raw: str, forbidden: set[str], who: str) -> None:
    leaked = sorted(slug for slug in forbidden if slug in raw)
    if leaked:
        raise StepFailure(f"ACL LEAK: {who} response contains forbidden doc_slug(s) {leaked}")
    ok(f"{who}: response body contains none of {len(forbidden)} forbidden doc_slug values")


async def _stream_chat(
    ctx: DemoContext, user: DemoUser, message: str, thread_id: str | None = None
) -> list[tuple[str, dict[str, Any]]]:
    payload: dict[str, Any] = {"message": message}
    if thread_id:
        payload["thread_id"] = thread_id
    events: list[tuple[str, dict[str, Any]]] = []
    for attempt in range(6):
        async with ctx.client.stream(
            "POST", "/api/v1/chat/stream", json=payload, headers=user.headers
        ) as resp:
            if resp.status_code == 429 and attempt < 5:
                await asyncio.sleep(min(float(resp.headers.get("Retry-After", "1")), 10.0))
                continue
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise StepFailure(f"chat stream as {user.name}: HTTP {resp.status_code} {body}")
            name: str | None = None
            async for line in resp.aiter_lines():
                if line.startswith("event: "):
                    name = line[len("event: ") :].strip()
                elif line.startswith("data: ") and name is not None:
                    data = json.loads(line[len("data: ") :])
                    events.append((name, data))
                    _print_event(name, data)
                elif not line:
                    name = None
        break
    print()
    return events


def _print_event(name: str, data: dict[str, Any]) -> None:
    if name == "thread":
        info(f"thread {data.get('thread_id')}")
    elif name == "node_start":
        info(f"node_start {data.get('node')}")
    elif name == "node_end":
        info(f"node_end   {data.get('node')} ({float(data.get('duration_ms', 0.0)):.1f} ms)")
    elif name == "retrieval":
        info(f"retrieval  hits={data.get('n_hits')} cache_hit={data.get('cache_hit')}")
    elif name == "token":
        sys.stdout.write(str(data.get("text", "")))
        sys.stdout.flush()
    elif name == "citations":
        info(f"\ncitations  {data.get('citations')}")
    elif name == "approval_required":
        info(f"approval_required ticket={data.get('ticket_ref')} id={data.get('ticket_id')}")
    elif name == "final":
        metrics = data.get("metrics", {})
        ttft = metrics.get("ttft_ms")
        ttft_s = f"{ttft:.1f}" if ttft is not None else "None"
        info(f"\nTTFT={ttft_s} ms  total_ms={float(metrics.get('total_ms', 0.0)):.1f}")
    elif name == "error":
        info(f"ERROR {data.get('code')}: {data.get('message')}")


def _last(events: list[tuple[str, dict[str, Any]]], name: str) -> dict[str, Any] | None:
    for event_name, data in reversed(events):
        if event_name == name:
            return data
    return None


# ---------------------------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------------------------


async def step_ingest(ctx: DemoContext) -> None:
    documents = load_manifest()["documents"]
    pending: list[tuple[DemoUser, str, dict[str, Any]]] = []
    for doc in documents:
        user = ctx.users[UPLOADERS[doc["tenant_id"]]]
        data = (REPO_ROOT / doc["path"]).read_bytes()
        _, body = await _upload(
            ctx, user, doc["filename"], data, "application/pdf", doc["allowed_roles"], doc["title"]
        )
        if body["slug"] != doc["slug"]:
            raise StepFailure(f"{doc['filename']}: expected slug {doc['slug']}, got {body['slug']}")
        pending.append((user, doc["slug"], body))
        info(f"uploaded {doc['slug']} ({doc['tenant_id']}) duplicate={body['duplicate']}")
    for user, slug, body in pending:
        await _wait_job(ctx, user, str(body["job_id"]), slug)
        ok(f"{slug}: job COMPLETED")
    check(len(pending) == len(documents), f"all {len(documents)} manifest PDFs COMPLETED")

    first = documents[0]
    user = ctx.users[UPLOADERS[first["tenant_id"]]]
    data = (REPO_ROOT / first["path"]).read_bytes()
    status, body = await _upload(
        ctx,
        user,
        first["filename"],
        data,
        "application/pdf",
        first["allowed_roles"],
        first["title"],
    )
    check(body["duplicate"] is True, f"re-upload of {first['slug']} reports duplicate=true")
    check(status == 200, "duplicate upload answers HTTP 200")


async def step_acl(ctx: DemoContext) -> None:
    acme, globex = _slugs_of("acme_corp"), _slugs_of("globex_inc")
    users = ctx.users

    res, raw = await _search(ctx, users["alice"], "salary band")
    _scan_leak(raw, globex | {COMPENSATION_SLUG}, "alice (acme employee) 'salary band'")
    check(
        COMPENSATION_SLUG not in {h["doc_slug"] for h in res["hits"]},
        f"alice gets zero hits from {COMPENSATION_SLUG}",
    )

    res, raw = await _search(ctx, users["carol"], "salary band")
    _scan_leak(raw, globex, "carol (acme hr_admin) 'salary band'")
    check(
        COMPENSATION_SLUG in {h["doc_slug"] for h in res["hits"]},
        f"carol gets hits from {COMPENSATION_SLUG}",
    )

    res, raw = await _search(ctx, users["dave"], "POL-SEC-014")
    _scan_leak(raw, acme, "dave (globex employee) 'POL-SEC-014'")
    hits = res["hits"]
    check(bool(hits), "dave gets hits for POL-SEC-014")
    check(
        all(h["doc_slug"].startswith("globex-") for h in hits), "every dave hit is a globex-* doc"
    )
    clause = "POL-SEC-014: User passwords must be rotated every"
    rotation = [h["content"] for h in hits if clause in h["content"]]
    check(
        any(f"{clause} 60 days" in c for c in rotation),
        "dave sees Globex's POL-SEC-014 rotation of 60 days",
    )
    check(
        not any(f"{clause} 90 days" in c for c in rotation),
        "dave never sees Acme's POL-SEC-014 rotation of 90 days",
    )

    query = "Northwind master services agreement liability"
    res, raw = await _search(ctx, users["bob"], query)
    _scan_leak(raw, globex, "bob (acme legal) MSA query")
    check(MSA_SLUG in {h["doc_slug"] for h in res["hits"]}, f"bob retrieves {MSA_SLUG}")

    res, raw = await _search(ctx, users["erin"], query)
    _scan_leak(raw, acme, "erin (globex legal) MSA query")
    check(
        not any(h["doc_slug"].startswith("acme-") for h in res["hits"]),
        "erin gets zero acme-* hits",
    )


async def step_rag(ctx: DemoContext) -> None:
    events = await _stream_chat(ctx, ctx.users["alice"], RAG_QUESTION)
    names = [n for n, _ in events]
    thread = _last(events, "thread")
    if thread:
        ctx.thread_ids.append(str(thread["thread_id"]))
    check("error" not in names, "stream has no error event")
    check(names[-1:] == ["done"], "stream ends with done")
    final = _last(events, "final")
    if final is None:
        raise StepFailure("no final event in stream")
    check(not final["refused"], "answer was not refused")
    check("node_start" in names and "retrieval" in names, "node and retrieval events streamed")
    check("token" in names, "answer tokens streamed")

    answer = str(final["answer"])
    pages = re.findall(rf"\[{re.escape(SEC_POLICY_SLUG)}:(\d+)\]", answer)
    check(bool(pages), f"answer carries a [{SEC_POLICY_SLUG}:N] citation")
    cited = {(c["doc"], str(c["page"])) for c in final["citations"]}
    check(
        any((SEC_POLICY_SLUG, p) in cited for p in pages),
        "citation matches a retrieved chunk (final.citations)",
    )
    metrics = final["metrics"]
    ttft, total = metrics.get("ttft_ms"), metrics.get("total_ms")
    check(
        ttft is not None and total is not None and ttft < total,
        f"ttft_ms ({ttft}) < total_ms ({total})",
    )
    if ctx.mode == "live":
        check("90" in answer, "live answer contains the value 90")


async def step_hitl(ctx: DemoContext) -> None:
    alice, bob, erin = ctx.users["alice"], ctx.users["bob"], ctx.users["erin"]
    events = await _stream_chat(ctx, alice, TICKET_MESSAGE)
    approval = _last(events, "approval_required")
    if approval is None:
        raise StepFailure("no approval_required event for the ticket request")
    thread = _last(events, "thread") or {}
    thread_id = approval.get("thread_id") or thread.get("thread_id")
    ticket_id, ticket_ref = approval.get("ticket_id"), approval.get("ticket_ref")
    check(bool(thread_id and ticket_id and ticket_ref), f"approval_required for {ticket_ref}")
    ctx.ticket_ids.append(str(ticket_id))
    ctx.thread_ids.append(str(thread_id))

    url = f"/api/v1/chat/{thread_id}/approve"
    resp = await _call(ctx, "POST", url, erin, json={"decision": "approve"})
    check(resp.status_code == 404, f"erin (other tenant) approve -> 404 (got {resp.status_code})")
    resp = await _call(ctx, "POST", url, alice, json={"decision": "approve"})
    check(resp.status_code == 403, f"alice self-approve -> 403 (got {resp.status_code})")

    resp = await _call(ctx, "POST", url, bob, json={"decision": "approve"})
    check(resp.status_code == 200, f"bob approve -> 200 (got {resp.status_code})")
    body = resp.json()
    check(body["ticket"]["status"] == "approved", "ticket status is approved")
    check(body["idempotent_replay"] is False, "first approve is not a replay")

    resp = await _call(ctx, "POST", url, bob, json={"decision": "approve"})
    check(resp.status_code == 200, f"bob repeats approve -> 200 (got {resp.status_code})")
    check(resp.json()["idempotent_replay"] is True, "second approve is idempotent_replay=true")

    with ctx.session_factory() as session:
        row = (
            session.execute(
                text(
                    "SELECT ticket_ref, status, created_by, reviewed_by, decision_reason "
                    "FROM compliance_tickets WHERE id = CAST(:id AS uuid)"
                ),
                {"id": str(ticket_id)},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise StepFailure(f"compliance_tickets row {ticket_id} not found")
    info(f"audit row: {dict(row)}")
    check(
        row["status"] == "approved"
        and row["created_by"] == "alice"
        and row["reviewed_by"] == "bob",
        "audit row: approved, created_by=alice, reviewed_by=bob",
    )


async def step_ingest_new_doc(ctx: DemoContext) -> None:
    carol = ctx.users["carol"]
    tag = uuid.uuid4().hex
    filename = f"demo-note-{tag[:8]}.md"
    content = (
        f"# Demo note {tag[:8]}\n\n"
        f"POL-DEMO-{tag[:6].upper()}: this generated note exists to exercise cache invalidation. "
        f"Its unique marker is {tag}.\n"
    )
    _, body = await _upload(
        ctx,
        carol,
        filename,
        content.encode("utf-8"),
        "text/markdown",
        ["employee", "hr_admin", "legal"],
        f"Demo note {tag[:8]}",
    )
    await _wait_job(ctx, carol, str(body["job_id"]), filename)
    ok(f"{filename}: job COMPLETED")
    info(f"job_id={body['job_id']} document_id={body['document_id']} slug={body['slug']}")


STEPS: dict[str, Callable[[DemoContext], Awaitable[None]]] = {
    "ingest": step_ingest,
    "acl": step_acl,
    "rag": step_rag,
    "hitl": step_hitl,
    "ingest-new-doc": step_ingest_new_doc,
}
DEFAULT_STEPS = ["ingest", "acl", "rag", "hitl"]


# ---------------------------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------------------------


def cleanup(ctx: DemoContext) -> None:
    """Remove the tickets/threads created by the HITL step (documents and keys are kept)."""
    with ctx.session_factory() as session:
        for ticket_id in ctx.ticket_ids:
            session.execute(
                text("DELETE FROM compliance_tickets WHERE id = CAST(:id AS uuid)"),
                {"id": ticket_id},
            )
        for thread_id in ctx.thread_ids:
            session.execute(
                text("DELETE FROM chat_threads WHERE thread_id = CAST(:id AS uuid)"),
                {"id": thread_id},
            )
        session.commit()
    ctx.ticket_ids.clear()
    ctx.thread_ids.clear()


async def run_steps(ctx: DemoContext, names: list[str]) -> list[StepResult]:
    results: list[StepResult] = []
    for index, name in enumerate(names):
        if index:
            await ctx.pause()
        header(f"Step: {name}")
        started = time.monotonic()
        try:
            await STEPS[name](ctx)
            result = StepResult(name, True, time.monotonic() - started)
            print(paint("green", f"  PASS {name}"))
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            result = StepResult(name, False, time.monotonic() - started, detail)
            print(paint("red", f"  FAIL {name}: {detail}"))
        results.append(result)
    return results


def print_summary(results: list[StepResult], total_s: float) -> int:
    header("Summary")
    print(f"  {'step':<18}{'result':<8}{'seconds':>8}")
    print(f"  {'-' * 18}{'-' * 8}{'-' * 8}")
    for r in results:
        label = paint("green", f"{'PASS':<8}") if r.passed else paint("red", f"{'FAIL':<8}")
        print(f"  {r.name:<18}{label}{r.elapsed_s:>8.1f}")
        if r.detail:
            print(f"      {r.detail}")
    failed = [r for r in results if not r.passed]
    print(
        f"\n  total elapsed: {total_s:.1f}s  ({len(results) - len(failed)}/{len(results)} passed)"
    )
    return 1 if failed else 0


async def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    session_factory = get_sync_sessionmaker()
    users = provision_users(session_factory, KEYS_FILE, reset=args.reset)
    header(f"Provisioned {len(users)} demo users ({KEYS_FILE.name})")
    for user in users.values():
        info(f"{user.name:<6} {user.tenant_id:<11} {','.join(user.roles)}")

    names = [args.only] if args.only else DEFAULT_STEPS
    async with httpx.AsyncClient(base_url=args.base_url, timeout=120.0) as client:
        ctx = DemoContext(
            client=client,
            users=users,
            session_factory=session_factory,
            mode=args.mode,
            fast=args.fast,
            poll_interval_s=0.5 if args.fast else 1.0,
        )
        results = await run_steps(ctx, names)
    if not args.keep:
        cleanup(ctx)
    return print_summary(results, time.monotonic() - started)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--fast", action="store_true", help="no sleeps/pauses")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--reset", action="store_true", help="revoke and recreate demo API keys")
    parser.add_argument("--keep", action="store_true", help="skip cleanup of demo tickets/threads")
    parser.add_argument("--only", choices=list(STEPS), default=None, help="run a single step")
    return parser


def main() -> None:
    global _COLOR_ON
    args = build_parser().parse_args()
    _COLOR_ON = _detect_color()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
