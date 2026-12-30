#!/usr/bin/env bash
# Phase-1 smoke test: health -> auth -> token -> upload -> poll job -> list documents -> duplicate.
# Needs a running stack (`make up`, or `make infra` + `make dev-api dev-worker`) and `curl`.
# Env: BASE_URL (default http://localhost:8000), PY (default python), SMOKE_TENANT (default acme_corp),
#      SMOKE_FILE (default tests/fixtures/sample_policy.pdf), SMOKE_TIMEOUT_S (default 120).
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
PY="${PY:-python}"
TENANT="${SMOKE_TENANT:-acme_corp}"
FILE="${SMOKE_FILE:-tests/fixtures/sample_policy.pdf}"
TIMEOUT_S="${SMOKE_TIMEOUT_S:-120}"

step() { printf '==> %s\n' "$*"; }
fail() { printf 'SMOKE FAILED: %s\n' "$*" >&2; exit 1; }
json() { "$PY" -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
status_of() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

step "liveness and readiness"
[ "$(status_of "$BASE_URL/healthz")" = "200" ] || fail "/healthz is not 200"
[ "$(status_of "$BASE_URL/readyz")" = "200" ] || fail "/readyz is not 200 (see: curl $BASE_URL/readyz)"

step "unauthenticated request is rejected"
[ "$(status_of "$BASE_URL/api/v1/documents")" = "401" ] || fail "expected 401 without credentials"

step "issue token for tenant '$TENANT' and make sure the tenant row exists"
TOKEN="$("$PY" scripts/issue_token.py --tenant "$TENANT" --sub smoke --roles hr_admin --ttl-minutes 30)"
"$PY" - "$TENANT" <<'PYEOF'
import sys

from sqlalchemy import create_engine, text

from app.config import get_settings

engine = create_engine(get_settings().DATABASE_URL_SYNC)
with engine.begin() as conn:
    conn.execute(
        text("INSERT INTO tenants (id, name) VALUES (:t, :t) ON CONFLICT (id) DO NOTHING"),
        {"t": sys.argv[1]},
    )
engine.dispose()
PYEOF
AUTH="Authorization: Bearer $TOKEN"

step "upload $FILE"
UPLOAD="$(curl -sf -X POST "$BASE_URL/api/v1/documents" -H "$AUTH" \
  -F "file=@$FILE" -F "allowed_roles=employee,hr_admin")" || fail "upload request failed"
echo "$UPLOAD"
JOB_ID="$(printf '%s' "$UPLOAD" | json job_id)"
DOC_ID="$(printf '%s' "$UPLOAD" | json document_id)"

step "poll job $JOB_ID (timeout ${TIMEOUT_S}s)"
deadline=$(( $(date +%s) + TIMEOUT_S ))
while :; do
  JOB="$(curl -sf "$BASE_URL/api/v1/jobs/$JOB_ID" -H "$AUTH")" || fail "job lookup failed"
  STATE="$(printf '%s' "$JOB" | json status)"
  echo "    status=$STATE"
  case "$STATE" in
    COMPLETED) break ;;
    DLQ) fail "job ended in DLQ: $JOB" ;;
  esac
  [ "$(date +%s)" -lt "$deadline" ] || fail "job did not complete within ${TIMEOUT_S}s (last status $STATE)"
  sleep 2
done

step "list documents"
LIST="$(curl -sf "$BASE_URL/api/v1/documents" -H "$AUTH")" || fail "list documents failed"
printf '%s' "$LIST" | "$PY" -c 'import json,sys; ids=[d["id"] for d in json.load(sys.stdin)]; sys.exit(0 if sys.argv[1] in ids else 1)' "$DOC_ID" \
  || fail "document $DOC_ID missing from the list"

step "duplicate upload is idempotent"
DUP_CODE="$(curl -s -o /tmp/smoke_dup.json -w '%{http_code}' -X POST "$BASE_URL/api/v1/documents" -H "$AUTH" \
  -F "file=@$FILE" -F "allowed_roles=employee,hr_admin")"
[ "$DUP_CODE" = "200" ] || fail "duplicate upload returned $DUP_CODE, expected 200"
[ "$(json job_id < /tmp/smoke_dup.json)" = "$JOB_ID" ] || fail "duplicate upload created a new job"
rm -f /tmp/smoke_dup.json

step "smoke test passed"
