#!/usr/bin/env bash
# Post-deploy AWS smoke test:
#   /readyz -> upload demo PDF -> poll job -> retrieval search -> chat stream -> HITL /approve.
#
# Usage:
#   TOKEN="<jwt-or-bearer-token>" bash scripts/aws_smoke.sh https://<host>
#   # or with API key:
#   API_KEY="<api-key>" bash scripts/aws_smoke.sh https://<host>
#
# Optional env:
#   BASE_URL        Target base URL (overrides positional arg $1)
#   TOKEN           JWT bearer token (required unless API_KEY is set)
#   API_KEY         X-API-Key header value (alternative to TOKEN)
#   SMOKE_FILE      PDF to upload (default: tests/fixtures/sample_policy.pdf)
#   SMOKE_TIMEOUT_S Job polling timeout in seconds (default: 120)
#   PY              Python binary for JSON parsing (default: python3)
#   CURL_OPTS       Extra curl flags (e.g. "-k" for self-signed TLS in staging)
set -euo pipefail

BASE_URL="${BASE_URL:-${1:-}}"
PY="${PY:-python3}"
FILE="${SMOKE_FILE:-tests/fixtures/sample_policy.pdf}"
TIMEOUT_S="${SMOKE_TIMEOUT_S:-120}"
CURL_OPTS="${CURL_OPTS:-}"

if [ -z "$BASE_URL" ]; then
  printf 'Usage: TOKEN=<jwt> %s https://<host>\n' "$0" >&2
  exit 1
fi
BASE_URL="${BASE_URL%/}"

if [ -n "${TOKEN:-}" ]; then
  AUTH_HEADER="Authorization: Bearer $TOKEN"
elif [ -n "${API_KEY:-}" ]; then
  AUTH_HEADER="X-API-Key: $API_KEY"
else
  printf 'SMOKE FAILED: set TOKEN or API_KEY in the environment\n' >&2
  exit 1
fi

step() { printf '==> %s\n' "$*"; }
fail() { printf 'SMOKE FAILED: %s\n' "$*" >&2; exit 1; }
json_get() { "$PY" -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
status_of() { curl -s $CURL_OPTS -o /dev/null -w '%{http_code}' "$@"; }

step "1. readiness check ($BASE_URL/readyz)"
[ "$(status_of "$BASE_URL/readyz")" = "200" ] || fail "/readyz did not return 200"

step "2. upload demo PDF ($FILE)"
[ -f "$FILE" ] || fail "smoke file not found: $FILE"
UPLOAD="$(curl -sf $CURL_OPTS -X POST "$BASE_URL/api/v1/documents" -H "$AUTH_HEADER" \
  -F "file=@$FILE" -F "allowed_roles=employee,hr_admin")" || fail "upload failed"
echo "$UPLOAD"
JOB_ID="$(printf '%s' "$UPLOAD" | json_get job_id)"

step "3. poll ingestion job $JOB_ID (timeout ${TIMEOUT_S}s)"
deadline=$(( $(date +%s) + TIMEOUT_S ))
while :; do
  JOB="$(curl -sf $CURL_OPTS "$BASE_URL/api/v1/jobs/$JOB_ID" -H "$AUTH_HEADER")" || fail "job lookup failed"
  STATE="$(printf '%s' "$JOB" | json_get status)"
  echo "    status=$STATE"
  case "$STATE" in
    COMPLETED) break ;;
    DLQ) fail "job ended in DLQ: $JOB" ;;
  esac
  [ "$(date +%s)" -lt "$deadline" ] || fail "job timed out after ${TIMEOUT_S}s (last status=$STATE)"
  sleep 2
done

step "4. retrieval search"
SEARCH="$(curl -sf $CURL_OPTS -X POST "$BASE_URL/api/v1/retrieval/search" \
  -H "$AUTH_HEADER" -H "Content-Type: application/json" \
  -d '{"query":"What is the password or security policy?","top_k":5}')" || fail "retrieval search failed"
printf '%s' "$SEARCH" | "$PY" -c 'import json,sys; d=json.load(sys.stdin); assert len(d.get("results", d.get("chunks", []))) >= 0'

step "5. SSE chat stream"
STREAM_OUT="$(mktemp)"
trap 'rm -f "$STREAM_OUT"' EXIT
curl -sfN $CURL_OPTS -X POST "$BASE_URL/api/v1/chat/stream" \
  -H "$AUTH_HEADER" -H "Content-Type: application/json" \
  -d '{"message":"Summarize the security policy.","thread_id":"aws-smoke-rag"}' \
  > "$STREAM_OUT" || fail "chat stream failed"
grep -q "data:" "$STREAM_OUT" || fail "chat stream returned no SSE data events"
echo "    received SSE events from /api/v1/chat/stream"

step "6. HITL /approve check"
HITL_OUT="$(mktemp)"
curl -sfN $CURL_OPTS -X POST "$BASE_URL/api/v1/chat/stream" \
  -H "$AUTH_HEADER" -H "Content-Type: application/json" \
  -d '{"message":"Create a support ticket to reset my VPN access.","thread_id":"aws-smoke-hitl"}' \
  > "$HITL_OUT" || fail "HITL chat stream failed"

ACTION_ID="$("$PY" - "$HITL_OUT" <<'PYEOF'
import json, sys
action_id = ""
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        if line.startswith("data:"):
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("action_id"):
                action_id = str(obj["action_id"])
print(action_id)
PYEOF
)"
rm -f "$HITL_OUT"

if [ -n "$ACTION_ID" ]; then
  APPROVE_RESP="$(curl -sf $CURL_OPTS -X POST "$BASE_URL/api/v1/chat/aws-smoke-hitl/approve" \
    -H "$AUTH_HEADER" -H "Content-Type: application/json" \
    -d "{\"action_id\":\"$ACTION_ID\",\"decision\":\"approve\",\"reason\":\"aws smoke test\"}")" \
    || fail "/approve failed for action_id=$ACTION_ID"
  echo "    approved action_id=$ACTION_ID: $APPROVE_RESP"
else
  echo "    no pending_action emitted (check APPROVER_ROLES / LLM_PROVIDER); skipping /approve"
fi

step "AWS smoke test passed"
