#!/usr/bin/env bash
# The Phases 6, 8 and 11 smoke run (#551) against a fresh database: the same
# set-up as smoke-ci.sh (throwaway keys, migrations as the owner, the core as
# jarvis_app), then smoke_p6_p8_p11.py, which starts the core itself
# (smoke_core_p6.py) and restarts it once. Locally, inside the dev container:
#
#   SMOKE_ADMIN_DATABASE_URL=postgresql://user:pass@host:5432/postgres \
#     bash infra/scripts/smoke-p6-ci.sh [run-name] [port]
#
# Also sets: a VAPID key (pushes are recorded locally, never sent), the
# Guardian monitor every minute, and a federation origin (no peer is ever
# contacted). Needs git, bash and ssh-keygen for the release check, and
# SMOKE_SCAN_REPO (a clone of this history) when the checkout's .git can't be
# read here. Prints none of the generated secrets.
set -euo pipefail
cd "$(dirname "$0")/../.."
RUN=${1:-p6}
PORT=${2:-8766}
ADMIN=${SMOKE_ADMIN_DATABASE_URL:?set SMOKE_ADMIN_DATABASE_URL}
[[ "$RUN" =~ ^[a-z0-9_]{1,32}$ ]] || { echo "run name: lowercase letters, digits, _"; exit 2; }
DB="smoke_${RUN}"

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

WORK=$(mktemp -d)  # 0700: keys' checkpoint, pushes, core log
trap 'rm -rf "$WORK"' EXIT
key() { python -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'; }
export JARVIS_ENVIRONMENT=local
OWNER_URL="${ADMIN%/*}/$DB"
export JARVIS_DATABASE_URL="$OWNER_URL"
export JARVIS_ENCRYPTION_KEYS="k1:$(key)"
export JARVIS_NAME_HASH_KEYS="n1:$(key)"
export JARVIS_AUDIT_KEYS="a1:$(key)"
export JARVIS_AUDIT_CHECKPOINT_PATH="$WORK/checkpoints.jsonl"
JARVIS_BOOTSTRAP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
export JARVIS_BOOTSTRAP_TOKEN
JARVIS_VAPID_PRIVATE_KEY="$(python -c 'from jarvis_core.push.webpush import Vapid; print(Vapid.generate())')"
export JARVIS_VAPID_PRIVATE_KEY
export JARVIS_VAPID_SUBJECT="mailto:smoke@example.test"
export JARVIS_GUARDIAN_MONITOR_MINUTES=1
export JARVIS_FEDERATION_ORIGIN="https://smoke.example.test"
export JARVIS_RUN_JOBS=true

python -m jarvis_core.migrate >"$WORK/migrate.log" 2>&1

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

rc=0
SMOKE_PORT="$PORT" SMOKE_WORKDIR="$WORK" SMOKE_BOOTSTRAP_TOKEN="$JARVIS_BOOTSTRAP_TOKEN" \
  SMOKE_DATABASE_URL="$OWNER_URL" python infra/scripts/smoke_p6_p8_p11.py || rc=$?

# The core log is checked for this run's secrets before any of it is shown
# or kept (the planted card, code and password are checked by the script).
APP_PASSWORD=${APP_URL#*jarvis_app:}
APP_PASSWORD=${APP_PASSWORD%%@*}
clean=1
for secret in "$JARVIS_ENCRYPTION_KEYS" "$JARVIS_NAME_HASH_KEYS" "$JARVIS_AUDIT_KEYS" \
  "$JARVIS_VAPID_PRIVATE_KEY" "$JARVIS_BOOTSTRAP_TOKEN" "$APP_PASSWORD"; do
  if grep -qF "${secret#*:}" "$WORK/core.log"; then
    echo "FAIL  core log contains a generated secret"
    clean=0
    rc=1
  fi
done
if [ "$clean" = 1 ]; then
  [ -z "${SMOKE_LOG_DIR:-}" ] || cp "$WORK/core.log" "$SMOKE_LOG_DIR/smoke_p6_core_$RUN.log"
  if [ "$rc" -ne 0 ]; then
    echo "--- last lines of the core log (no tokens are logged) ---"
    tail -n 40 "$WORK/core.log" || true
  fi
fi
exit "$rc"
