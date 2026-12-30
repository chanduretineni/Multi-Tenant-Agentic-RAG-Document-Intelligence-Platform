"""CLI tool for streaming chat and HITL approval over SSE."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import httpx

CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
BOLD = "\033[1m"
RESET = "\033[0m"


def _headers(api_key: str | None, token: str | None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"
    elif api_key:
        headers["X-API-Key"] = api_key.strip()
    return headers


def handle_approve(args: argparse.Namespace) -> None:
    headers = _headers(args.api_key, args.token)
    if not args.api_key and not args.token:
        print(f"{RED}Error: either --token or --api-key must be provided.{RESET}", file=sys.stderr)
        sys.exit(1)

    url = f"{args.base_url.rstrip('/')}/api/v1/chat/{args.thread_id}/approve"
    payload: dict[str, Any] = {"decision": args.decision}
    if args.reason:
        payload["reason"] = args.reason

    with httpx.Client(timeout=30.0) as client:
        try:
            resp = client.post(url, json=payload, headers=headers)
        except Exception as exc:
            print(f"{RED}Connection error: {exc}{RESET}", file=sys.stderr)
            sys.exit(1)

        if resp.status_code != 200:
            err_msg = resp.text
            print(
                f"{RED}Error ({resp.status_code}): {err_msg}{RESET}",
                file=sys.stderr,
            )
            sys.exit(1)

        print(f"{GREEN}{BOLD}Response (HTTP {resp.status_code}):{RESET}")
        print(json.dumps(resp.json(), indent=2))


def handle_stream(args: argparse.Namespace) -> None:
    headers = _headers(args.api_key, args.token)
    if not args.api_key and not args.token:
        print(f"{RED}Error: either --token or --api-key must be provided.{RESET}", file=sys.stderr)
        sys.exit(1)

    url = f"{args.base_url.rstrip('/')}/api/v1/chat/stream"
    payload: dict[str, Any] = {"message": args.message}
    if args.thread:
        payload["thread_id"] = args.thread

    token_streamed = False

    with httpx.Client(timeout=120.0) as client:
        try:
            with client.stream("POST", url, json=payload, headers=headers) as response:
                if response.status_code != 200:
                    raw_err = response.read().decode("utf-8", errors="replace")
                    print(
                        f"{RED}Error ({response.status_code}): {raw_err}{RESET}",
                        file=sys.stderr,
                    )
                    sys.exit(1)

                event_name: str | None = None
                for line in response.iter_lines():
                    if not line:
                        event_name = None
                        continue

                    if line.startswith(":"):
                        # Comment / ping
                        continue

                    if line.startswith("event: "):
                        event_name = line[len("event: ") :].strip()
                        continue

                    if line.startswith("data: "):
                        raw_data = line[len("data: ") :].strip()
                        try:
                            data = json.loads(raw_data)
                        except json.JSONDecodeError:
                            data = {"raw": raw_data}

                        _process_event(event_name, data, token_streamed)
                        if event_name == "token":
                            token_streamed = True

        except Exception as exc:
            print(f"\n{RED}Stream connection error: {exc}{RESET}", file=sys.stderr)
            sys.exit(1)


def _process_event(event: str | None, data: dict[str, Any], token_streamed: bool) -> None:
    if event == "thread":
        tid = data.get("thread_id")
        rid = data.get("request_id")
        print(f"{CYAN}{BOLD}[thread]{RESET} {CYAN}thread_id={tid} request_id={rid}{RESET}")
    elif event == "node_start":
        print(f"{YELLOW}[node_start]{RESET} {data.get('node')}")
    elif event == "node_end":
        dur = data.get("duration_ms", 0.0)
        summary = data.get("summary", "")
        print(f"{YELLOW}[node_end]{RESET} {data.get('node')} ({dur:.1f}ms) {summary}")
    elif event == "retrieval":
        print(
            f"{BLUE}[retrieval]{RESET} mode={data.get('mode')} hits={data.get('n_hits')} "
            f"cache={data.get('cache_hit')} retrieval_ms={data.get('retrieval_ms', 0):.1f} "
            f"rerank_ms={data.get('rerank_ms', 0):.1f} top_score={data.get('top_score')}"
        )
    elif event == "token":
        text = data.get("text", "")
        sys.stdout.write(text)
        sys.stdout.flush()
    elif event == "citations":
        cits = data.get("citations", [])
        if cits:
            print(f"\n{MAGENTA}[citations]{RESET} {cits}")
    elif event == "approval_required":
        print(
            f"\n{RED}{BOLD}[APPROVAL REQUIRED]{RESET}\n"
            f"  Ticket: {data.get('ticket_ref')} ({data.get('ticket_id')})\n"
            f"  Action: {data.get('action')}\n"
            f"  Args: {json.dumps(data.get('args', {}))}\n"
            f"  Approve URL: {data.get('approve_url')}"
        )
    elif event == "final":
        if not token_streamed and data.get("answer"):
            print(f"\n{data.get('answer')}")
        elif not token_streamed and data.get("refused"):
            print(f"\n{YELLOW}[Refused: {data.get('refusal_reason')}]{RESET}")
        metrics = data.get("metrics", {})
        ttft = metrics.get("ttft_ms")
        ttft_str = f"{ttft:.1f}" if ttft is not None else "None"
        total = metrics.get("total_ms", 0.0)
        tokens = metrics.get("prompt_tokens", 0) + metrics.get("completion_tokens", 0)
        cost = metrics.get("usd_cost", 0.0)
        print(
            f"\n{GREEN}{BOLD}TTFT={ttft_str}ms total={total:.1f}ms "
            f"tokens={tokens} cost=${cost:.6f}{RESET}"
        )
    elif event == "error":
        err_code = data.get("code")
        err_msg = data.get("message")
        print(f"\n{RED}{BOLD}[ERROR]{RESET} {err_code}: {err_msg}", file=sys.stderr)
    elif event == "done":
        pass


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default="http://localhost:8000", help="API base URL")
    parser.add_argument("--api-key", default=None, help="API key")
    parser.add_argument("--token", default=None, help="JWT bearer token")


def build_approve_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Approve or reject a pending compliance ticket")
    _add_common_args(parser)
    parser.add_argument("thread_id", help="Thread UUID")
    parser.add_argument("--decision", choices=["approve", "reject"], required=True, help="Decision")
    parser.add_argument("--reason", default=None, help="Reason for rejection or note")
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Multi-Tenant Agentic RAG Chat CLI")
    _add_common_args(parser)
    parser.add_argument("message", nargs="?", default=None, help="Message to send to chat")
    parser.add_argument(
        "--thread", "--thread-id", dest="thread", default=None, help="Thread UUID to continue"
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    value_flags = {"--base-url", "--api-key", "--token", "--thread", "--thread-id"}
    first_pos_idx: int | None = None
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok in value_flags:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        first_pos_idx = i
        break

    if first_pos_idx is not None and raw_argv[first_pos_idx] == "approve":
        approve_argv = raw_argv[:first_pos_idx] + raw_argv[first_pos_idx + 1 :]
        args = build_approve_parser().parse_args(approve_argv)
        handle_approve(args)
        return

    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if args.message:
        handle_stream(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
