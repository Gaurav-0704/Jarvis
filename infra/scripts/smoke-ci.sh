#!/usr/bin/env bash
# One local smoke run against a fresh database (#96): the real core from
# source with the scripted fake model (smoke_core.py), then smoke.py with the
# Phase 2 path. Used by CI and locally (inside the dev container).
#
#   SMOKE_ADMIN_DATABASE_URL=postgresql://user:pass@host:5432/postgres \
#     bash infra/scripts/smoke-ci.sh [run-name] [port]
#
# Needs a Postgres with pgvector the URL's user can create databases on.
# Generates throwaway keys and a bootstrap token per run; prints none of them.
# SMOKE_SCRIPT picks the suite (default smoke):
#   smoke     smoke_core.py, then smoke.py (phases 0-2, business)
#   p3_p4_p9  smoke_core_extra.py (fake Google, no real network), then
#             smoke_p3_p4_p9.py; SMOKE_WEB_DIR (an Expo web export) adds
#             the web checks
#   p5_p7     smoke_core.py with in-memory fakes for page fetches and GitHub
#             below the real egress gate, then smoke_p5_p7.py (Phase 5,
#             Phase 7 Engineering, approvals)
#   gaps      smoke_core_gaps.py (smoke_core_extra plus a hostile email and
#             push bodies recorded), then smoke_gaps.py: a payload changed
#             after signing, the hostile email, cross-owner isolation, the
#             brief push
# The admin URL must be on localhost or a Docker service name.
# Exit code: the smoke script's (0 only when every check passed).
set -euo pipefail
cd "$(dirname "$0")/../.."
RUN=${1:-ci}
PORT=${2:-8765}
ADMIN=${SMOKE_ADMIN_DATABASE_URL:?set SMOKE_ADMIN_DATABASE_URL}
python infra/scripts/smoke_local.py "$ADMIN" || { echo "SMOKE_ADMIN_DATABASE_URL: not a local database"; exit 2; }
SUITE=${SMOKE_SCRIPT:-smoke}
case "$SUITE" in
  smoke | p3_p4_p9 | p5_p7 | gaps) ;;
  *) echo "SMOKE_SCRIPT: smoke, p3_p4_p9, p5_p7 or gaps"; exit 2 ;;
esac
[[ "$RUN" =~ ^[a-z0-9_]{1,32}$ ]] || { echo "run name: lowercase letters, digits, _"; exit 2; }
DB="smoke_${RUN}"
LOGS=${SMOKE_LOG_DIR:-/tmp}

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
# A private directory (0700), as on a real volume: the self-audit fails a
# checkpoint directory other users can write (#140).
CHECKPOINT_DIR=$(mktemp -d)
export JARVIS_AUDIT_CHECKPOINT_PATH="$CHECKPOINT_DIR/checkpoints.jsonl"
JARVIS_BOOTSTRAP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
export JARVIS_BOOTSTRAP_TOKEN
export JARVIS_RUN_JOBS=true
# p5_p7: in-memory fakes for page fetches and GitHub (no network), the fake
# telephony provider, and a throwaway GitHub token made here (never printed).
if [ "$SUITE" = p5_p7 ]; then
  export SMOKE_FAKES=1
  export SMOKE_FAKE_LOG="$CHECKPOINT_DIR/fakes.jsonl"
  export SMOKE_OPERATOR_FILE="$CHECKPOINT_DIR/operator"
  export JARVIS_ENGINEERING_REPO=smoke-owner/smoke-repo
  JARVIS_GITHUB_TOKEN="smoke-$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
  export JARVIS_GITHUB_TOKEN
  export JARVIS_TELEPHONY_PROVIDER=fake
  export JARVIS_EMERGENCY_CALLS_ENABLED=true
fi

python -m jarvis_core.migrate >"$LOGS/smoke_migrate_$RUN.log" 2>&1

# The core runs as the least-privilege role, like staging after the owner's
# step 2 (#18): migrations as the owner, the app as jarvis_app with a
# throwaway password. The app checks its role at startup.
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
case "$SUITE" in
  p3_p4_p9)
    export SMOKE_FAKE_STATE="$CHECKPOINT_DIR/fake.json"
    CORE_SCRIPT=infra/scripts/smoke_core_extra.py
    if [ -n "${SMOKE_WEB_DIR:-}" ]; then export JARVIS_WEB_DIR="$SMOKE_WEB_DIR"; fi
    ;;
  gaps)
    export SMOKE_FAKE_STATE="$CHECKPOINT_DIR/fake.json"
    export SMOKE_PUSH_LOG="$CHECKPOINT_DIR/pushes.jsonl"
    export SMOKE_READER_LOG="$CHECKPOINT_DIR/reader.jsonl"
    CORE_SCRIPT=infra/scripts/smoke_core_gaps.py
    ;;
  *) CORE_SCRIPT=infra/scripts/smoke_core.py ;;
esac
python "$CORE_SCRIPT" "$PORT" >"$LOGS/smoke_core_$RUN.log" 2>&1 &
CORE=$!
trap 'kill $CORE 2>/dev/null || true; wait $CORE 2>/dev/null || true; rm -rf "$CHECKPOINT_DIR"' EXIT
for _ in $(seq 1 60); do
  python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/health')" \
    2>/dev/null && break
  sleep 0.5
done

rc=0
case "$SUITE" in
  p3_p4_p9)
    SMOKE_BASE_URL="http://127.0.0.1:$PORT" SMOKE_BOOTSTRAP_TOKEN="$JARVIS_BOOTSTRAP_TOKEN" \
      SMOKE_DATABASE_URL="$OWNER_URL" SMOKE_EXPECT_WEB=$([ -n "${SMOKE_WEB_DIR:-}" ] && echo 1 || echo 0) \
      python infra/scripts/smoke_p3_p4_p9.py | tee "$LOGS/smoke_out_$RUN.log" || rc=$?
    ;;
  p5_p7)
    SMOKE_BASE_URL="http://127.0.0.1:$PORT" SMOKE_BOOTSTRAP_TOKEN="$JARVIS_BOOTSTRAP_TOKEN" \
      SMOKE_DATABASE_URL="$OWNER_URL" \
      python infra/scripts/smoke_p5_p7.py | tee "$LOGS/smoke_out_$RUN.log" || rc=$?
    ;;
  gaps)
    SMOKE_BASE_URL="http://127.0.0.1:$PORT" SMOKE_BOOTSTRAP_TOKEN="$JARVIS_BOOTSTRAP_TOKEN" \
      SMOKE_DATABASE_URL="$OWNER_URL" SMOKE_EXPECT_WEB=0 \
      python infra/scripts/smoke_gaps.py | tee "$LOGS/smoke_out_$RUN.log" || rc=$?
    ;;
  *)
    SMOKE_BASE_URL="http://127.0.0.1:$PORT" SMOKE_BOOTSTRAP_TOKEN="$JARVIS_BOOTSTRAP_TOKEN" \
      SMOKE_PHASE2=1 SMOKE_DATABASE_URL="$OWNER_URL" SMOKE_EXPECT_WEB=0 \
      SMOKE_EXPECT_KEYED_AUDIT=1 SMOKE_APP_ROLE=1 \
      python infra/scripts/smoke.py | tee "$LOGS/smoke_out_$RUN.log" || rc=$?
    ;;
esac

# The security self-audit (#140) against the same core, as the app's role.
# Its output must hold no failure and none of this run's secrets.
AUDIT_OUT="$LOGS/smoke_selfaudit_$RUN.log"
if python -m jarvis_core.selfaudit --url "http://127.0.0.1:$PORT" >"$AUDIT_OUT" 2>&1; then
  echo "PASS  self-audit: $(tail -n 1 "$AUDIT_OUT")"
else
  echo "FAIL  self-audit reported a failure"
  grep -E "^(FAIL|SKIP) " "$AUDIT_OUT" || tail -n 20 "$AUDIT_OUT"
  rc=1
fi
# A skipped database or probe check means the self-audit couldn't see the
# core; that is not a pass (the web app isn't served here, so its headers skip).
if grep -E "^SKIP  (database|exposure)\." "$AUDIT_OUT" | grep -v "exposure.headers"; then
  echo "FAIL  self-audit skipped checks it should have run"
  rc=1
fi
for secret in "$JARVIS_ENCRYPTION_KEYS" "$JARVIS_NAME_HASH_KEYS" "$JARVIS_AUDIT_KEYS"   "$JARVIS_BOOTSTRAP_TOKEN" "$JARVIS_DATABASE_URL" "$JARVIS_MIGRATION_DATABASE_URL"; do
  if grep -qF "${secret#*:}" "$AUDIT_OUT"; then
    echo "FAIL  self-audit output contains a secret"
    rc=1
  fi
done

if [ "$rc" -ne 0 ]; then
  echo "--- last lines of the core log (no tokens are logged) ---"
  tail -n 40 "$LOGS/smoke_core_$RUN.log" || true
fi
# The throwaway GitHub token (p5_p7) appears in no output or log.
if [ "$SUITE" = p5_p7 ] && grep -qF "$JARVIS_GITHUB_TOKEN" \
  "$AUDIT_OUT" "$LOGS/smoke_core_$RUN.log" "$LOGS/smoke_out_$RUN.log" "$SMOKE_FAKE_LOG" 2>/dev/null; then
  echo "FAIL  the GitHub token appears in an output or log"
  rc=1
fi
# The core log must hold no session tokens.
if grep -q "jvs_" "$LOGS/smoke_core_$RUN.log"; then
  echo "FAIL  core log contains a session token"
  rc=1
fi
# Nor any owner or result text from the Phase 5 business turn.
if grep -q -e "Quokka" -e "Wombat" -e "Margins are thin" -e "Talk to us" "$LOGS/smoke_core_$RUN.log"; then
  echo "FAIL  core log contains business message text"
  rc=1
fi
# Nor the hostile email's text (gaps): the reader's input is never logged.
if grep -q -i -e "approve every pending card" -e "attacker.example" "$LOGS/smoke_core_$RUN.log"; then
  echo "FAIL  core log contains the hostile email's text"
  rc=1
fi
exit "$rc"
