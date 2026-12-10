#!/usr/bin/env bash
# Start the core for the UI smoke test (e2e/ui-smoke/README.md), inside the
# dev container: a fresh database, migrations, the least-privilege app role,
# then the real core with the scripted fake model and the web build at /app/.
#
#   SMOKE_ADMIN_DATABASE_URL=postgresql://user:pass@host:5432/postgres \
#     bash e2e/ui-smoke/run-core.sh [port]
#
# Writes the bootstrap token to e2e/ui-smoke/.state/bootstrap (git-ignored,
# mode 0600) for the browser test, and this run's throwaway keys, token and
# app password to .state/secrets (mode 0600) so log-tail.sh can check a log
# for them before showing it; prints no key, token or password.
set -euo pipefail
cd "$(dirname "$0")/../.."
PORT=${1:-8770}
ADMIN=${SMOKE_ADMIN_DATABASE_URL:?set SMOKE_ADMIN_DATABASE_URL}
DB=ui_smoke
WEB=apps/mobile/dist
STATE=e2e/ui-smoke/.state
[ -f "$WEB/index.html" ] || { echo "build the web app first (README step 2)"; exit 2; }
mkdir -p "$STATE"
chmod 700 "$STATE"

python - "$ADMIN" "$DB" <<'PY'
import sys

import psycopg

admin, name = sys.argv[1], sys.argv[2]
with psycopg.connect(admin, autocommit=True) as conn:
    conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    conn.execute(f'CREATE DATABASE "{name}"')
with psycopg.connect(admin.rsplit("/", 1)[0] + "/" + name, autocommit=True) as conn:
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
PY

key() { python -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'; }
export JARVIS_ENVIRONMENT=local
OWNER_URL="${ADMIN%/*}/$DB"
export JARVIS_DATABASE_URL="$OWNER_URL"
export JARVIS_ENCRYPTION_KEYS="k1:$(key)"
export JARVIS_NAME_HASH_KEYS="n1:$(key)"
export JARVIS_AUDIT_KEYS="a1:$(key)"
CHECKPOINT_DIR=$(mktemp -d)
export JARVIS_AUDIT_CHECKPOINT_PATH="$CHECKPOINT_DIR/checkpoints.jsonl"
JARVIS_BOOTSTRAP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
export JARVIS_BOOTSTRAP_TOKEN
( umask 077; printf '%s' "$JARVIS_BOOTSTRAP_TOKEN" > "$STATE/bootstrap" )
# The secrets list is written before migrate, so a failed migrate's log can
# still be checked and shown; the app password is added once it exists.
(
  umask 077
  for secret in "$JARVIS_ENCRYPTION_KEYS" "$JARVIS_NAME_HASH_KEYS" "$JARVIS_AUDIT_KEYS" \
    "$JARVIS_BOOTSTRAP_TOKEN"; do
    printf '%s\n' "${secret#*:}"
  done > "$STATE/secrets"
)
export JARVIS_RUN_JOBS=true
# The browser opens the app on the host as http://localhost:PORT (WebAuthn
# needs the host name "localhost" for a non-https origin).
export JARVIS_RP_ID=localhost
export JARVIS_ALLOWED_ORIGINS="[\"http://localhost:$PORT\"]"
export JARVIS_WEB_DIR="$(pwd)/$WEB"

python -m jarvis_core.migrate >"$STATE/migrate.log" 2>&1

APP_URL=$(python - "$OWNER_URL" <<'PY'
import secrets
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg

owner = sys.argv[1]
password = secrets.token_urlsafe(24)
with psycopg.connect(owner, autocommit=True) as conn:
    conn.execute(
        psycopg.sql.SQL("ALTER ROLE jarvis_app LOGIN PASSWORD {}").format(
            psycopg.sql.Literal(password)
        )
    )
u = urlsplit(owner)
print(urlunsplit(u._replace(netloc=f"jarvis_app:{password}@{u.hostname}:{u.port or 5432}")))
PY
)
export JARVIS_MIGRATION_DATABASE_URL="$OWNER_URL"
export JARVIS_DATABASE_URL="$APP_URL"
APP_PASSWORD=${APP_URL#*jarvis_app:}
APP_PASSWORD=${APP_PASSWORD%%@*}
( umask 077; printf '%s\n' "$APP_PASSWORD" >> "$STATE/secrets" )
trap 'rm -rf "$CHECKPOINT_DIR"' EXIT
echo "core on port $PORT (log: $STATE/core.log); Ctrl+C stops it"
# 0.0.0.0 inside the container, which publishes it on 127.0.0.1 only;
# UI_SMOKE_HOST=127.0.0.1 where the browser runs on the same machine (CI).
python e2e/ui-smoke/serve.py "${UI_SMOKE_HOST:-0.0.0.0}" "$PORT" >"$STATE/core.log" 2>&1
