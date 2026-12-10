#!/usr/bin/env bash
# Phase 10 smoke test (local): two real cores, each on its own fresh
# database, keys, port and federation origin (smoke_p10_core.py), then
# smoke_p10.py drives the whole federation flow between them.
#
#   SMOKE_ADMIN_DATABASE_URL=postgresql://user:pass@host:5432/postgres \
#     bash infra/scripts/smoke-p10.sh [port-a] [port-b]
#
# Needs a Postgres with pgvector the URL's user can create databases on
# (inside the dev container). Zero cost: no model, no Google account, no
# tailnet. Generates throwaway keys and bootstrap tokens per run and prints
# none of them. Exit code: smoke_p10.py's (0 only when every check passed).
set -euo pipefail
cd "$(dirname "$0")/../.."
PORT_A=${1:-8791}
PORT_B=${2:-8792}
ADMIN=${SMOKE_ADMIN_DATABASE_URL:?set SMOKE_ADMIN_DATABASE_URL}
LOGS=${SMOKE_LOG_DIR:-/tmp}
HOST_A=alice-fed.tail1111.ts.net
HOST_B=bob-fed.tail2222.ts.net
WORK=$(mktemp -d)  # 0700: checkpoints and the fake calendars
PIDS=()
cleanup() {
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  for pid in "${PIDS[@]}"; do wait "$pid" 2>/dev/null || true; done
  rm -rf "$WORK"
}
trap cleanup EXIT

key() { python -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'; }
token() { python -c 'import secrets; print(secrets.token_urlsafe(24))'; }

fresh_db() {  # name -> the owner URL of a new database with pgvector
  python - "$ADMIN" "$1" <<'PY'
import sys
import psycopg
admin, name = sys.argv[1], sys.argv[2]
with psycopg.connect(admin, autocommit=True) as conn:
    conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    conn.execute(f'CREATE DATABASE "{name}"')
url = admin.rsplit("/", 1)[0] + "/" + name
with psycopg.connect(url, autocommit=True) as conn:
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
print(url)
PY
}

# One throwaway password for the cluster's least-privilege role, set once
# (both cores run as it, each on its own database).
APP_PASSWORD=$(token)
app_url() {
  python - "$1" "$APP_PASSWORD" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit
u = urlsplit(sys.argv[1])
print(urlunsplit(u._replace(netloc=f"jarvis_app:{sys.argv[2]}@{u.hostname}:{u.port or 5432}")))
PY
}

start_core() {  # name port own-host peer-host peer-port boot-var
  local name=$1 port=$2 host=$3 peer=$4 peer_port=$5
  local owner
  owner=$(fresh_db "smoke_p10_$name")
  printf -v "DB_$name" %s "$owner"  # for the smoke's hour shift
  mkdir -p "$WORK/$name"
  (
    export JARVIS_ENVIRONMENT=local
    export JARVIS_DATABASE_URL="$owner"
    export JARVIS_ENCRYPTION_KEYS="k1:$(key)"
    export JARVIS_NAME_HASH_KEYS="n1:$(key)"
    export JARVIS_AUDIT_KEYS="a1:$(key)"
    export JARVIS_AUDIT_CHECKPOINT_PATH="$WORK/$name/checkpoints.jsonl"
    export JARVIS_BOOTSTRAP_TOKEN="$6"
    export JARVIS_RUN_JOBS=true
    export JARVIS_FEDERATION_ORIGIN="https://$host"
    # The fake Google's app (no secret: the fake accepts any client).
    export JARVIS_GOOGLE_CLIENT_ID=smoke.apps.googleusercontent.com
    export JARVIS_GOOGLE_CLIENT_SECRET=smoke-not-a-secret
    export JARVIS_GOOGLE_REDIRECT_URI=http://localhost:8081/app/google-callback
    python -m jarvis_core.migrate >"$LOGS/smoke_p10_migrate_$name.log" 2>&1
    python - "$owner" "$APP_PASSWORD" <<'PY'
import sys
import psycopg
with psycopg.connect(sys.argv[1], autocommit=True) as conn:
    conn.execute(
        psycopg.sql.SQL("ALTER ROLE jarvis_app LOGIN PASSWORD {}").format(
            psycopg.sql.Literal(sys.argv[2])
        )
    )
PY
    export JARVIS_MIGRATION_DATABASE_URL="$owner"
    JARVIS_DATABASE_URL=$(app_url "$owner")
    export JARVIS_DATABASE_URL
    export SMOKE_PEERS="$peer=$peer_port"
    export SMOKE_CALENDAR_FILE="$WORK/$name/calendar.json"
    exec python infra/scripts/smoke_p10_core.py "$port"
  ) >"$LOGS/smoke_p10_core_$name.log" 2>&1 &
  PIDS+=($!)
}

healthy() {
  for _ in $(seq 1 90); do
    python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$1/health')" \
      2>/dev/null && return 0
    sleep 0.5
  done
  echo "core on port $1 did not start; see $LOGS/smoke_p10_core_*.log"
  return 1
}

BOOT_A=$(token)
BOOT_B=$(token)
start_core a "$PORT_A" "$HOST_A" "$HOST_B" "$PORT_B" "$BOOT_A"
healthy "$PORT_A"  # one at a time: both set the same role's password
start_core b "$PORT_B" "$HOST_B" "$HOST_A" "$PORT_A" "$BOOT_B"
healthy "$PORT_B"

rc=0
SMOKE_A_URL="http://127.0.0.1:$PORT_A" SMOKE_A_BOOT="$BOOT_A" \
  SMOKE_A_CALENDAR="$WORK/a/calendar.json" \
  SMOKE_B_URL="http://127.0.0.1:$PORT_B" SMOKE_B_BOOT="$BOOT_B" \
  SMOKE_B_CALENDAR="$WORK/b/calendar.json" \
  SMOKE_A_DATABASE_URL="$DB_a" SMOKE_B_DATABASE_URL="$DB_b" \
  python infra/scripts/smoke_p10.py | tee "$LOGS/smoke_p10_out.log" || rc=$?

# No secret of this run may appear in any output or log.
for secret in "$BOOT_A" "$BOOT_B" "$APP_PASSWORD"; do
  if grep -rqF -- "$secret" "$LOGS"/smoke_p10_*.log; then
    echo "FAIL  a secret of this run appears in a log"
    rc=1
  fi
done
exit "$rc"
